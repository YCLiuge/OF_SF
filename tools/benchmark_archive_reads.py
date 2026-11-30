"""Exercise native archive reads and competing durable writes on an isolated game server."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, ExitStack
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns


def measure(server, assets, readers, writers, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / p) for p in ("app", "app/upstream", "tests")] + [
        str(assets / "vendor" / p) for p in ("common", platform)]
    from local_game_service import LocalGameService, MsgId, pb
    from local_identity import LocalIdentity
    from test_game_archive import request
    from test_game_realm import login, join
    from utils import db

    with TemporaryDirectory(prefix="of-archive-reads-") as temp:
        root = Path(temp)
        identity = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(identity, root, assets / "resources", port=0)
        host.start()
        peers = []
        with ExitStack() as sockets:
            sockets.callback(host.stop)
            for i in range(readers + writers):
                profile = identity.create_profile(f"Archive{i}")
                sock, _, pid = login(host.port, identity.issue_ticket(*profile))
                sockets.enter_context(sock)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                join(sock)
                peers.append((sock, pid))
                initial = pb.SetArchiveInfoReq(key="modern", value=f"start-{pid}")
                ack = request(sock, MsgId.SetArchiveInfoReq, MsgId.SetArchiveInfoRsp, initial, pb.SetArchiveInfoRsp, 16)
                assert (ack.status, ack.value) == (pb.StatusCode_OK, initial.value)
            with host.lock, db.conn:
                db.conn.executemany("INSERT INTO player_kv VALUES(?,'archive','legacy',?)",
                                    [(pid, f"old-{pid}".encode()) for _, pid in peers])
                assert db.conn.execute("PRAGMA synchronous").fetchone() == (2,)
                assert db.conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)

            gate = Barrier(len(peers) + 1)
            def worker(i):
                sock, pid = peers[i]
                samples = []
                proof = sha256()
                keys = (("modern", f"start-{pid}"), ("legacy", f"old-{pid}"), ("absent", ""), ("BlessingTreeTutotal", "1"))
                gate.wait()
                for n in range(rounds):
                    if i < readers:
                        key, expected = keys[n % len(keys)]
                        kind, reply = MsgId.GetArchiveInfoReq, MsgId.GetArchiveInfoRsp
                        msg, cls = pb.GetArchiveInfoReq(key=key), pb.GetArchiveInfoRsp
                    else:
                        key, expected = "modern", f"{pid}-{n}"
                        kind, reply = MsgId.SetArchiveInfoReq, MsgId.SetArchiveInfoRsp
                        msg, cls = pb.SetArchiveInfoReq(key=key, value=expected), pb.SetArchiveInfoRsp
                    start = perf_counter_ns()
                    rsp = request(sock, kind, reply, msg, cls, 20+n)
                    samples.append(perf_counter_ns() - start)
                    assert (rsp.status, rsp.key, rsp.value) == (pb.StatusCode_OK, key, expected)
                    proof.update(rsp.SerializeToString())
                return samples, proof.digest()

            with ThreadPoolExecutor(max_workers=len(peers)) as pool:
                tasks = [pool.submit(worker, i) for i in range(len(peers))]
                started = perf_counter_ns()
                gate.wait()
                results = [task.result() for task in tasks]
                elapsed = (perf_counter_ns() - started) / 1e9
        with closing(sqlite3.connect(root / "game.sqlite")) as conn:
            expected = {pid: f"start-{pid}" if i < readers else f"{pid}-{rounds-1}" for i, (_, pid) in enumerate(peers)}
            assert dict(conn.execute("SELECT player_id,value FROM private_archive WHERE key='modern'")) == expected
        result = {"readers": readers, "writers": writers, "requests": rounds * len(peers),
                  "requests_per_s": round(rounds * len(peers) / elapsed, 1),
                  "reply_sha256": sha256(b"".join(proof for _, proof in results)).hexdigest()}
        for label, groups in (("read", results[:readers]), ("write", results[readers:])):
            durations = sorted(t for samples, _ in groups for t in samples)
            if durations:
                for pct in (50, 95, 99):
                    result[f"{label}_p{pct}_ms"] = round(durations[ceil(pct * len(durations) / 100)-1] / 1e6, 3)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--readers", type=int, default=4)
    parser.add_argument("--writers", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=120)
    args = parser.parse_args()
    if args.readers < 1 or args.writers < 0 or args.readers + args.writers > 96 or args.rounds < 1:
        parser.error("Choose at least one reader and round, nonnegative writers and at most 96 players")
    print(json.dumps(measure(args.server.resolve(), (args.assets or args.server).resolve(), args.readers, args.writers, args.rounds)))
