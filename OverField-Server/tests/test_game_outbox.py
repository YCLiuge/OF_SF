import asyncio
from contextlib import ExitStack
import signal
import socket
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from local_game_service import GameOutbox, LocalGameService, MsgId, Session
from local_game_wire import RealmSenders, buffered_input, read_exact


class GameOutboxTests(unittest.TestCase):
    def test_heartbeat_wakes_all_queued_writers_after_dispatch_even_on_error(self):
        service = LocalGameService.__new__(LocalGameService)
        service.senders = object()
        service.handlers = {MsgId.PlayerPingReq: object()}
        for fail in (False, True):
            queues = [GameOutbox(), GameOutbox()]
            writers = [Mock(), Mock()]
            for out, writer in zip(queues, writers):
                out.attach(writer)
            def dispatch(*args):
                for out in queues:
                    self.assertTrue(out.offer(b"ping"))
                    self.assertTrue(out.offer(b"event"))
                for writer in writers:
                    writer.wake.assert_not_called()
                if fail:
                    raise ValueError("test failure after publication")
            service._dispatch_gameplay = dispatch
            call = lambda: service._dispatch(SimpleNamespace(logged_in=True), MsgId.PlayerPingReq, 1, b"")
            if fail:
                with self.assertRaises(ValueError):
                    call()
            else:
                call()
            for out, writer in zip(queues, writers):
                writer.wake.assert_called_once()
                self.assertEqual(out.next_write(), b"pingevent")
                self.assertTrue(out.offer(b"next"))
                self.assertEqual(writer.wake.call_count, 2)

    def test_output_loop_preserves_host_signal_wakeup(self):
        with ExitStack() as stack:
            read, write = socket.socketpair()
            stack.enter_context(read)
            stack.enter_context(write)
            write.setblocking(False)
            prior = signal.set_wakeup_fd(write.fileno())
            stack.callback(signal.set_wakeup_fd, prior)
            senders = RealmSenders()
            senders.close()
            self.assertEqual(signal.set_wakeup_fd(-1), write.fileno())

    def connections(self, stack, count):
        senders = RealmSenders()
        stack.callback(senders.close)
        pairs = []
        for pid in range(count):
            server, client = socket.socketpair()
            stack.enter_context(server)
            stack.enter_context(client)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            server.setblocking(False)
            client.settimeout(5)
            session = Session(server, str(pid), pid, "sender")
            session.start_sender(senders)
            stack.callback(self.close_writer, session)
            pairs.append((session, client))
        return senders, pairs

    def close_writer(self, session):
        session.disconnect()
        self.assertTrue(session.writer.finished.wait(5))

    def test_slow_socket_keeps_fifo_and_releases_other_peers(self):
        with ExitStack() as stack:
            senders, ((slow, reader), (fast, other)) = self.connections(stack, 2)
            # Windows loopback may accept the full frame regardless of SO_SNDBUF.
            # Force one short send and hold its continuation until the fast peer reads.
            real_socket = slow.sock
            slow.writer.socket = Mock(wraps=real_socket)
            slow.writer.socket.send.side_effect = lambda frame: real_socket.send(frame[:4])
            blocked = Event()
            resume = asyncio.Event()
            send_rest = slow.writer._send_rest
            async def pause_tail(data):
                blocked.set()
                await resume.wait()
                await send_rest(data)
            slow.writer._send_rest = pause_tail
            first = bytes(range(256)) * 8192
            self.assertTrue(slow.outbox.offer(first))
            self.assertTrue(blocked.wait(5))
            self.assertEqual(slow.outstanding, len(first))
            self.assertTrue(slow.outbox.offer(b"second partial write"))
            slow.outbox.put_nowait(None)
            self.assertTrue(fast.outbox.offer(b"independent"))
            self.assertEqual(read_exact(other, 11), b"independent")
            senders.loop.call_soon_threadsafe(resume.set)
            self.assertEqual(read_exact(reader, len(first) + 20), first + b"second partial write")
            self.assertTrue(slow.writer.finished.wait(5))
            self.assertTrue(slow.running)
            self.assertEqual(slow.outstanding, 0)

    def test_abort_pending_output_and_input_timeout(self):
        with ExitStack() as stack:
            senders, ((session, client),) = self.connections(stack, 1)
            with buffered_input(session.sock, timeout=0.03) as source:
                with self.assertRaises(TimeoutError):
                    source.read(1)
                client.sendall(b"ok")
                self.assertEqual(source.read(2), b"ok")
            blocked = Event()
            async def pending_send(sock, data):
                blocked.set()
                await asyncio.Event().wait()
            senders.loop.sock_sendall = pending_send
            session.writer.socket = Mock(wraps=session.sock)
            session.writer.socket.send.side_effect = BlockingIOError
            self.assertTrue(session.outbox.offer(bytes(2 * 1024 * 1024)))
            self.assertTrue(blocked.wait(5))
            self.close_writer(session)
            self.assertEqual(session.outstanding, 0)
            self.assertEqual(session.writer.output_socket.fileno(), -1)

    def test_fifo_and_logout_barrier(self):
        out = GameOutbox()
        for frame in (b"one", b"two", b"three"):
            self.assertTrue(out.offer(frame))
        out.put_nowait(None)
        self.assertTrue(out.offer(b"four"))
        self.assertEqual(out.next_write(), b"onetwothree")
        self.assertIsNone(out.next_write())
        self.assertEqual(out.next_write(), b"four")

    def test_bounded_writes_keep_original_large_frames_intact(self):
        out = GameOutbox()
        chunk = bytes(out.batch_bytes)
        large = chunk + b"x"
        for frame in (b"a", chunk, large, b"b"):
            self.assertTrue(out.offer(frame))
        for expected in (b"a", chunk, large, b"b"):
            self.assertEqual(out.next_write(), expected)

    def test_limits_cover_backlog_and_bytes_in_flight(self):
        out = GameOutbox()
        large = bytes(out.max_bytes)
        self.assertTrue(out.offer(large))
        self.assertIs(out.next_write(), large)
        self.assertFalse(out.offer(b"a"))
        out.sent(len(large))
        for _ in range(out.maxsize):
            self.assertTrue(out.offer(b"x"))
        self.assertFalse(out.offer(b"y"))
        self.assertEqual(out.outstanding, out.maxsize)
        batch = out.next_write()
        self.assertEqual(batch, b"x" * out.maxsize)
        self.assertTrue(out.offer(b"z"))
        self.assertFalse(out.offer(b"y"))
        out.sent(len(batch))
        self.assertEqual(out.next_write(), b"z")
        out.sent(1)
        self.assertEqual(out.outstanding, 0)


if __name__ == "__main__":
    unittest.main()
