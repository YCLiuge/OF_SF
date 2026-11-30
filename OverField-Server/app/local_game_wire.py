"""Bounded native TCP framing, buffered input and nonblocking realm output."""
import asyncio
from concurrent.futures import Future
import io
import math
import select
import struct
from threading import Event, Lock, Thread
from time import monotonic

from proto.net_pb2 import PacketHead

MAX_BODY = 2 * 1024 * 1024
MAX_HEADER = 128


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
    return io.BufferedReader(raw, buffer_size=4096)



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
                n = int.from_bytes(src[pos:pos+width], "little")
                pos += width
            n += 1
            if pos + n > len(src) or len(out) + n > size:
                raise ValueError("invalid literal size")
            out.extend(src[pos:pos+n])
            pos += n
        else:
            width = (1, 2, 4)[kind-1]
            if pos + width > len(src):
                raise ValueError("short copy offset")
            offset = int.from_bytes(src[pos:pos+width],"little")
            pos += width
            if kind == 1:
                offset |= (tag & 224) << 3
                n = ((tag >> 2) & 7) + 4
            else:
                n = (tag >> 2) + 1
            if not 0 < offset <= len(out) or len(out) + n > size:
                raise ValueError("invalid snappy back reference")
            if n <= offset:
                out.extend(out[len(out)-offset:len(out)-offset+n])
            else:
                period = out[-offset:]
                out.extend((period * ((n+offset-1)//offset))[:n])
    if len(out) != size:
        raise ValueError("snappy size mismatch")
    return bytes(out)


def _receive(source, read):
    header_size = struct.unpack(">H", read(source, 2))[0]
    if not 0 < header_size <= MAX_HEADER:
        raise ValueError("invalid header size")
    h = PacketHead.FromString(read(source, header_size))
    if not h.msg_id or h.body_len > MAX_BODY or h.flag not in (0,1) or h.total_pack_count>1:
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
    if len(body) > MAX_BODY:
        return None  # Session.send retains its normal validation order for oversized frames.
    header = PacketHead(msg_id=msg_id, body_len=len(body), packet_id=0)
    frames = {}

    def encode_for(sequence):
        frame = frames.get(sequence)
        if frame is None:
            header.seq_id = sequence
            serialized = header.SerializeToString()
            frame = struct.pack(">H", len(serialized)) + serialized + body
            frames[sequence] = frame
        return frame

    return encode_for


def encode(msg_id, body, packet_id=0, sequence=0):
    if len(body)>MAX_BODY:
        raise ValueError("response too large")
    h=PacketHead(msg_id=msg_id,body_len=len(body),packet_id=packet_id,seq_id=sequence).SerializeToString()
    return struct.pack(">H",len(h))+h+body


NO_FRAME = object()


class RealmSenders:
    def __init__(self):
        self.ready = {}
        self.lock = Lock()
        started = Future()
        self.thread = Thread(target=self._run, args=(started,), daemon=True, name="private-game-output")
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
        # A broadcast can make hundreds of outboxes ready under the scene lock.
        # Wake the loop once for the whole set. Socket I/O takes place off that lock.
        with self.lock:
            wake = not self.ready
            self.ready[writer] = None
        if wake:
            self.loop.call_soon_threadsafe(self._dispatch)

    def _dispatch(self):
        with self.lock:
            ready, self.ready = self.ready, {}
        for writer in ready:
            writer.pump()

    def close(self):
        # All native connection handlers have waited for their writer to finish.
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()


class SessionWriter:
    def __init__(self, senders, session):
        self.senders = senders
        self.session = session
        self.finished = Event()
        self.pending = None
        self.output_socket = None
        self.socket = session.sock
        if self.socket.gettimeout():
            # Both objects use the same nonblocking OS endpoint. Only the
            # input view performs Python's synchronous per-call timeout wait.
            self.output_socket = self.socket.dup()
            try:
                self.output_socket.setblocking(False)
            except BaseException:
                self.output_socket.close()
                raise
            self.socket = self.output_socket

    def wake(self):
        self.senders.schedule(self)

    def pump(self):
        session = self.session
        if session is None:
            return
        if self.pending is not None:
            if not session.running:
                self.pending.cancel()
            return
        if session.running:
            # Bound the work for one connection before servicing the next ready peer.
            for _ in range(4):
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
                    self.pending = self.senders.loop.create_task(self._send_rest(memoryview(frame)[count:]))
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
        deadline = self.senders.loop.time() + 120
        while remaining:
            sent = await asyncio.wait_for(self.senders.loop.sock_sendall(self.output_socket, remaining),
                                          deadline - self.senders.loop.time())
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

