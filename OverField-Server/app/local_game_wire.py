"""Bounded native TCP framing, buffered input and sharded nonblocking realm output."""
import asyncio
from concurrent.futures import Future
from contextlib import suppress
import io
import math
import os
import select
import socket
import struct
from threading import Event, Lock, Thread
from time import monotonic

from proto.net_pb2 import PacketHead

MAX_BODY = 2 * 1024 * 1024
MAX_HEADER = 128


def _build_varint_table(limit=16384):
    table = [b""] * limit
    for n in range(limit):
        if n < 0x80:
            table[n] = bytes((n,))
        else:
            table[n] = bytes(((n & 0x7F) | 0x80, n >> 7))
    return tuple(table)


_SMALL_VARINTS = _build_varint_table()


def _varint(value):
    if 0 <= value < 16384:
        return _SMALL_VARINTS[value]
    if value < 0 or value > 0xFFFFFFFF:
        raise ValueError("uint32 out of range")
    out = bytearray()
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _encode_packet_head(msg_id, body_len, packet_id=0, sequence=0):
    # Proto3 canonical field order for PacketHead:
    # 1: packet_id (\x08), 2: msg_id (\x10), 4: body_len (\x20), 6: seq_id (\x30)
    parts = []
    if packet_id:
        parts.append(b"\x08" + _varint(packet_id))
    if msg_id:
        parts.append(b"\x10" + _varint(msg_id))
    if body_len:
        parts.append(b"\x20" + _varint(body_len))
    if sequence:
        parts.append(b"\x30" + _varint(sequence))
    head = b"".join(parts)
    hlen = len(head)
    return bytes((hlen >> 8, hlen & 0xFF)) + head


class _SocketInput(io.RawIOBase):
    def __init__(self, sock):
        self.readinto = sock.recv_into

    def readable(self):
        return True


class _TimedInput(io.RawIOBase):
    """Wait for input on a nonblocking game socket while its writer runs independently."""
    def __init__(self, sock, timeout):
        self.sock = sock
        self.timeout = timeout
        self.poller = None
        if hasattr(select, "poll"):
            # poll accepts high-numbered descriptors on large Linux realms.
            self.poller = select.poll()
            self.poller.register(sock, select.POLLIN)

    def readable(self):
        return True

    def readinto(self, buffer):
        deadline = monotonic() + self.timeout
        while True:
            try:
                return self.sock.recv_into(buffer)
            except (BlockingIOError, InterruptedError):
                pass
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out reading a native frame")
            if self.poller is None:
                select.select([self.sock], [], [], remaining)
            else:
                self.poller.poll(math.ceil(remaining * 1000))


def buffered_input(sock, *, timeout=None):
    # socket.makefile() defers the actual socket close. On Windows the acceptor
    # must close the socket to wake a timed receive immediately during shutdown.
    raw = _SocketInput(sock) if timeout is None else _TimedInput(sock, timeout)
    return io.BufferedReader(raw, buffer_size=16384)


def read_exact(sock, size):
    output = bytearray(size)
    view = memoryview(output)
    while view:
        n = sock.recv_into(view)
        if not n:
            raise EOFError
        view = view[n:]
    return bytes(output)


def decode_snappy(src):
    # Snappy block-format preamble is an unsigned little-endian base-128 length.
    pos = 0
    size = 0
    for shift in (0, 7, 14, 21, 28):
        if pos >= len(src):
            raise ValueError("short snappy preamble")
        octet = src[pos]
        pos += 1
        size |= (octet & 127) << shift
        if not octet & 128:
            break
    else:
        raise ValueError("invalid snappy length")
    if size > MAX_BODY:
        raise ValueError("decoded message too large")
    out = bytearray()
    while pos < len(src):
        tag = src[pos]
        pos += 1
        kind = tag & 3
        if kind == 0:
            n = tag >> 2
            if n >= 60:
                width = n - 59
                if pos + width > len(src):
                    raise ValueError("short literal length")
                n = int.from_bytes(src[pos:pos + width], "little")
                pos += width
            n += 1
            if pos + n > len(src) or len(out) + n > size:
                raise ValueError("invalid literal size")
            out.extend(src[pos:pos + n])
            pos += n
        else:
            width = (1, 2, 4)[kind - 1]
            if pos + width > len(src):
                raise ValueError("short copy offset")
            offset = int.from_bytes(src[pos:pos + width], "little")
            pos += width
            if kind == 1:
                offset |= (tag & 224) << 3
                n = ((tag >> 2) & 7) + 4
            else:
                n = (tag >> 2) + 1
            if not 0 < offset <= len(out) or len(out) + n > size:
                raise ValueError("invalid snappy back reference")
            if n <= offset:
                out.extend(out[len(out) - offset:len(out) - offset + n])
            else:
                period = out[-offset:]
                out.extend((period * ((n + offset - 1) // offset))[:n])
    if len(out) != size:
        raise ValueError("snappy size mismatch")
    return bytes(out)


def _receive(source, read):
    prefix = read(source, 2)
    header_size = (prefix[0] << 8) | prefix[1]
    if not 0 < header_size <= MAX_HEADER:
        raise ValueError("invalid header size")
    h = PacketHead.FromString(read(source, header_size))
    if not h.msg_id or h.body_len > MAX_BODY or h.flag not in (0, 1) or h.total_pack_count > 1:
        raise ValueError("unsupported frame")
    body = read(source, h.body_len)
    return h, decode_snappy(body) if h.flag else body


def receive(sock):
    # The handshake can hand this socket off to a different reader midstream.
    return _receive(sock, read_exact)


def _read_buffered(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise EOFError
    return data


def receive_buffered(stream):
    return _receive(stream, _read_buffered)


def broadcast_frames(msg_id, body):
    """Share immutable frames within one broadcast when receivers have the same sequence."""
    body_len = len(body)
    if body_len > MAX_BODY:
        return None  # Session.send retains its normal validation order for oversized frames.
    fixed_head = (b"\x10" + _varint(msg_id) if msg_id else b"") + (b"\x20" + _varint(body_len) if body_len else b"")
    fixed_len = len(fixed_head)
    frames = {}

    def encode_for(sequence):
        frame = frames.get(sequence)
        if frame is None:
            if sequence:
                seq_bytes = b"\x30" + _varint(sequence)
                hlen = fixed_len + len(seq_bytes)
                frame = bytes((hlen >> 8, hlen & 0xFF)) + fixed_head + seq_bytes + body
            else:
                frame = bytes((fixed_len >> 8, fixed_len & 0xFF)) + fixed_head + body
            frames[sequence] = frame
        return frame

    return encode_for


def encode(msg_id, body, packet_id=0, sequence=0):
    body_len = len(body)
    if body_len > MAX_BODY:
        raise ValueError("response too large")
    return _encode_packet_head(msg_id, body_len, packet_id, sequence) + body


NO_FRAME = object()


class _SenderShard:
    __slots__ = ("ready", "lock", "thread", "loop")

    def __init__(self, index):
        self.ready = {}
        self.lock = Lock()
        started = Future()
        self.thread = Thread(target=self._run, args=(started,), daemon=True, name=f"private-game-output-{index}")
        self.thread.start()
        self.loop = started.result()

    @staticmethod
    def _run(started):
        # A proactor constructed on the main thread replaces its signal wakeup FD.
        try:
            loop = asyncio.new_event_loop()
        except BaseException as error:
            started.set_exception(error)
            return
        try:
            started.set_result(loop)
            loop.run_forever()
        finally:
            loop.close()

    def schedule(self, writer):
        with self.lock:
            wake = not self.ready
            self.ready[writer] = None
        if wake:
            self.loop.call_soon_threadsafe(self._dispatch)

    def schedule_batch(self, writers):
        with self.lock:
            wake = not self.ready
            for writer in writers:
                self.ready[writer] = None
        if wake:
            self.loop.call_soon_threadsafe(self._dispatch)

    def _dispatch(self):
        with self.lock:
            ready, self.ready = self.ready, {}
        for writer in ready:
            writer.pump()

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()


class RealmSenders:
    def __init__(self, shards=1):
        if not 1 <= shards <= 32:
            raise ValueError("OF_GAME_SEND_SHARDS must be in 1..32")
        self._shards = []
        try:
            for i in range(shards):
                self._shards.append(_SenderShard(i))
        except BaseException:
            self.close()
            raise
        first = self._shards[0]
        self.loop = first.loop
        self.ready = first.ready
        self.lock = first.lock
        self.thread = first.thread

    @classmethod
    def configured(cls):
        raw = os.getenv("OF_GAME_SEND_SHARDS")
        if raw is None:
            count = min(4, max(1, (os.cpu_count() or 2) // 2))
        else:
            count = int(raw)
        return cls(shards=count)

    @property
    def shard_count(self):
        return len(self._shards)

    def shard_for(self, key):
        return self._shards[key % len(self._shards)]

    def schedule(self, writer):
        writer._shard.schedule(writer)

    def wake_all(self, writers):
        if not writers:
            return
        if len(self._shards) == 1:
            self._shards[0].schedule_batch(writers)
            return
        grouped = {}
        for writer in writers:
            shard = getattr(writer, "_shard", None)
            if shard is None:
                writer.wake()
            else:
                grouped.setdefault(shard, []).append(writer)
        for shard, batch in grouped.items():
            shard.schedule_batch(batch)

    def close(self):
        for shard in self._shards:
            shard.close()


class SessionWriter:
    def __init__(self, senders, session):
        self.senders = senders
        self._shard = senders.shard_for(session.player_id)
        self.session = session
        self.finished = Event()
        self.pending = None
        self.output_socket = None
        self.socket = session.sock
        with suppress(OSError):
            self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.socket.gettimeout():
            # Both objects use the same nonblocking OS endpoint. Only the
            # input view performs Python's synchronous per-call timeout wait.
            self.output_socket = self.socket.dup()
            try:
                self.output_socket.setblocking(False)
                with suppress(OSError):
                    self.output_socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except BaseException:
                self.output_socket.close()
                raise
            self.socket = self.output_socket

    def wake(self):
        self._shard.schedule(self)

    def pump(self):
        session = self.session
        if session is None:
            return
        if self.pending is not None:
            if not session.running:
                self.pending.cancel()
            return
        if session.running:
            # Drain up to 16 coalesced batches per turn before yielding to the next peer.
            for _ in range(16):
                if not session.running:
                    break
                frame = session.outbox.next_write(block=False)
                if frame is NO_FRAME:
                    return
                if frame is None:
                    break  # FIFO logout fence
                try:
                    count = self.socket.send(frame)
                    if not count:
                        raise ConnectionError("Native socket closed during write")
                except (BlockingIOError, InterruptedError):
                    count = 0
                except OSError:
                    session.outbox.sent(len(frame))
                    session.disconnect()
                    break
                if count < len(frame):
                    self.pending = self._shard.loop.create_task(self._send_rest(memoryview(frame)[count:]))
                    self.pending.add_done_callback(lambda task: self._complete(task, len(frame)))
                    return
                session.outbox.sent(count)
            else:
                if not session.outbox.empty():
                    self.wake()
                return
        session.outbox.attach(None)
        if self.output_socket is not None:
            self.output_socket.close()
        self.session = None
        self.finished.set()

    async def _send_rest(self, remaining):
        # IOCP must see the same socket object on subsequent backpressured writes.
        # Keep its handle valid through cancellation if the input worker disconnects.
        if self.output_socket is None:
            self.output_socket = self.session.sock.dup()
            with suppress(OSError):
                self.output_socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        loop = self._shard.loop
        deadline = loop.time() + 120
        while remaining:
            sent = await asyncio.wait_for(loop.sock_sendall(self.output_socket, remaining),
                                          deadline - loop.time())
            if sent is None:  # Selector loop completed the entire buffer.
                return
            if not sent:
                raise ConnectionError("Native socket closed during write")
            # Windows reports the completed overlapped write length.
            remaining = remaining[sent:]

    def _complete(self, task, size):
        self.pending = None
        self.session.outbox.sent(size)
        if not task.cancelled() and task.exception() is not None:
            self.session.disconnect()
        self.pump()
