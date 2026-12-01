"""Optional read-only processes for bounded, unfiltered equipment pages."""
import logging
import os
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
import struct
import subprocess
import sys
from threading import Event, Lock, Thread, Timer


_REQUEST = struct.Struct("!IIII")
_SIZE = struct.Struct("!I")
_REVISION_BYTES = 32  # 16-byte database epoch followed by the owner's 16-byte change token.
_KINDS = ("weapon", "armor", "poster", "pet")
_TIMEOUT = 0.25
_START_TIMEOUT = 10.0
_log = logging.getLogger("overfield.inventory.reader")


def _kill(process):
    if process is not None:
        try:
            process.kill()
        except OSError:
            pass  # It may already have exited.


class _Page:
    def __init__(self, process, request):
        self.process = process
        self.request = request
        self.done = Event()
        self.payload = None


class _Worker:
    def __init__(self, path):
        self.path = path
        self.slot = Lock()
        self.state = Lock()
        self.process = None
        self.ready = False
        self.closed = Event()
        self.tasks = Queue(maxsize=1)
        self.thread = Thread(target=self._run, daemon=True, name="inventory-read-ipc")
        self.thread.start()

    def read(self, request):
        if not self.slot.acquire(False):
            return None
        try:
            with self.state:
                if not self.ready or self.closed.is_set():
                    return None
                job = _Page(self.process, request)
                try:
                    self.tasks.put_nowait(job)
                except Full:
                    return None
            if job.done.wait(_TIMEOUT):
                return job.payload
            with self.state:
                if self.process is job.process:
                    self.ready = False
                    _kill(self.process)
            return None
        finally:
            self.slot.release()

    def _expire_start(self, process):
        with self.state:
            if self.process is process and not self.ready:
                _kill(process)

    def _run(self):
        from local_game_wire import MAX_BODY

        while not self.closed.is_set():
            process = None
            try:
                # A dedicated entry point works for embedded hosts and unguarded
                # launch scripts. No server main module, listener or game DB is inherited.
                process = subprocess.Popen(
                    [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(self.path)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    close_fds=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                with self.state:
                    self.process = process
                    if self.closed.is_set():
                        return
                timeout = Timer(_START_TIMEOUT, self._expire_start, (process,))
                timeout.daemon = True
                timeout.start()
                try:
                    if process.stdout.read(1) != b"R":
                        raise OSError("worker startup failed")
                    with self.state:
                        self.ready = not self.closed.is_set()
                finally:
                    timeout.cancel()
                while not self.closed.is_set():
                    try:
                        job = self.tasks.get(timeout=1)
                    except Empty:
                        # A timed-out child may have already filled the OS pipe
                        # before it was killed. Detect its exit even on an idle shard.
                        if process.poll() is not None:
                            raise OSError("inventory worker exited")
                        continue
                    if job is None:
                        return
                    try:
                        if job.process is not process:
                            continue
                        process.stdin.write(job.request)
                        process.stdin.flush()
                        size, = _SIZE.unpack(process.stdout.read(_SIZE.size))
                        if size > MAX_BODY:
                            raise ValueError("oversized inventory worker response")
                        if size:
                            revision = process.stdout.read(_REVISION_BYTES)
                            data = process.stdout.read(size)
                            if len(revision) != _REVISION_BYTES or len(data) != size:
                                raise EOFError("incomplete inventory worker response")
                            job.payload = (revision, data)
                    finally:
                        job.done.set()
            except (OSError, EOFError, ValueError, struct.error):
                if not self.closed.is_set():
                    _log.warning("Inventory read worker disconnected, using the gameplay handler until restart")
            finally:
                with self.state:
                    self.process = None
                    self.ready = False
                if process is not None:
                    _kill(process)
                    process.wait()
                    try:
                        process.stdin.close()
                    except OSError:
                        pass  # A dead child may have left a buffered write.
                    process.stdout.close()
            self.closed.wait(2)

    def close(self):
        with self.state:
            self.closed.set()
            self.ready = False
            _kill(self.process)  # Also releases a partial pipe read.
            try:
                self.tasks.put_nowait(None)
            except Full:
                pass
        self.thread.join()
        try:
            waiting = self.tasks.get_nowait()
            if waiting is not None:
                waiting.done.set()
        except Empty:
            pass


class InventoryReadWorkers:
    @classmethod
    def configured(cls, path, conn):
        from utils import inventory_index

        count = int(os.environ.get("OF_INVENTORY_READ_WORKERS", "0"))
        if not 0 <= count <= 16:
            raise ValueError("OF_INVENTORY_READ_WORKERS must be in 0..16")
        try:
            enabled = count and conn.execute("PRAGMA main.journal_mode").fetchone()[0] == "wal"
            if conn is not None:
                inventory_index.configure_revisions(conn, enabled)
        except sqlite3.Error:
            _log.warning("Inventory revision setup unavailable, using the gameplay handler", exc_info=True)
            return None
        if not enabled:
            return None
        return cls(path, count)

    def __init__(self, path, count):
        self.shards = []
        try:
            for _ in range(count):
                self.shards.append(_Worker(path))
        except BaseException:
            self.close()
            raise

    def read(self, uid, kind, start, end):
        request = _REQUEST.pack(uid, _KINDS.index(kind), start, end)
        return self.shards[uid % len(self.shards)].read(request)

    def close(self):
        for shard in self.shards:
            shard.close()


def _serve(path):
    from contextlib import closing

    app = Path(__file__).resolve().parent
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(app), str(app / "upstream"), str(app.parent / "vendor/common"),
                    str(app.parent / "vendor" / platform)]
    from google.protobuf.message import DecodeError
    from local_game_wire import MAX_BODY
    from private_inventory import fill_page
    from proto import net_pb2 as pb
    from utils import inventory_index

    replies = (pb.GetWeaponRsp, pb.GetArmorRsp, pb.GetPosterRsp, pb.GetPetRsp)
    mmap_mib = int(os.environ.get("OF_GAME_DB_MMAP_MIB", "0"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0,
                                 isolation_level=None, cached_statements=256)) as reader:
        if reader.execute("PRAGMA main.journal_mode").fetchone() != ("wal",):
            return
        if mmap_mib > 0:
            reader.execute(f"PRAGMA main.mmap_size = {mmap_mib * 1048576}")
        output = sys.stdout.buffer
        output.write(b"R")
        output.flush()
        while raw := sys.stdin.buffer.read(_REQUEST.size):
            uid, kind, start, end = _REQUEST.unpack(raw)
            payload = b""
            if kind < len(replies) and 128 <= end - start <= 512:
                response = replies[kind]()
                try:
                    snapshot = inventory_index.committed_page(reader, uid, _KINDS[kind], None, start, end,
                                                              with_revision=True)
                    if snapshot is not None:
                        revision, result = snapshot
                        response.status = fill_page(response, _KINDS[kind], start, result)
                        if response.ByteSize() <= MAX_BODY:
                            payload = response.SerializeToString()
                except (sqlite3.Error, DecodeError):
                    pass  # The authoritative handler reports dirty or invalid saves.
            output.write(_SIZE.pack(len(payload)))
            if payload:
                output.write(revision)
                output.write(payload)
            output.flush()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
