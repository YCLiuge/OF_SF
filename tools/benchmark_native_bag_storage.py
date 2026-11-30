"""Compare the production dynamic-chest pickup handler on Linux SQLite and a private PostgreSQL.

Run from Linux with python3 tools/benchmark_native_bag_storage.py --pg-bin /usr/lib/postgresql/14/bin.
The original handler, receipt callbacks, resource tables, protobuf replies and full bag
notices run on both engines. Timings exclude setup, client TCP, the game dispatcher and
other gameplay. SQLite uses one locked writer. PostgreSQL uses one connection per role
with libpq prepared statements and text-format bytea. Throughput counts fresh grants and
includes time spent replaying packets. Per-grant latency excludes response validation.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack, nullcontext
import ctypes
from hashlib import sha256
import json
from math import ceil
import os
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Lock, local
from time import perf_counter_ns
from types import SimpleNamespace

from benchmark_economy_storage import PgConnection, postgres, libpq


def pg_library():
    pq = libpq()
    ptr, uint, integer, string = ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_char_p
    for name, result, args in (
        ("PQprepare", ptr, [ptr,string,string,integer,ptr]),
        ("PQexecPrepared", ptr, [ptr,string,integer,ctypes.POINTER(string),ptr,ptr,integer]),
        ("PQftype", uint, [ptr,integer]),
    ):
        fn = getattr(pq, name)
        fn.restype, fn.argtypes = result, args
    return pq


class Rows(list):
    def fetchone(self):
        return self[0] if self else None


class PgBag(PgConnection):
    """libpq binding for the native handler's integer and blob SQL parameters and results."""
    def __init__(self, pq, directory):
        super().__init__(pq, directory)
        self.prepared = {}

    def check(self, result):
        if not result or self.pq.PQresultStatus(result) not in (1, 2):
            raise RuntimeError(self.pq.PQerrorMessage(self.conn).decode())

    def execute(self, sql, values=()):
        name = self.prepared.get(sql)
        if name is None:
            statement = sql
            if statement.startswith("INSERT OR REPLACE INTO private_temp_pack"):
                statement = statement.replace("INSERT OR REPLACE", "INSERT", 1)
                statement += " ON CONFLICT(player_id,slot) DO UPDATE SET detail=excluded.detail"
            parts = statement.split("?")
            assert len(parts) == len(values) + 1
            statement = parts[0] + "".join(f"${i}{part}" for i, part in enumerate(parts[1:], 1))
            name = f"bag_{len(self.prepared)}".encode()
            result = self.pq.PQprepare(self.conn, name, statement.encode(), len(values), None)
            try:
                self.check(result)
            finally:
                self.pq.PQclear(result)
            self.prepared[sql] = name
        encoded = [(b"\\x" + value.hex().encode()) if isinstance(value, bytes) else str(int(value)).encode()
                   for value in values]
        params = (ctypes.c_char_p * len(values))(*encoded)
        result = self.pq.PQexecPrepared(self.conn, name, len(values), params, None, None, 0)
        try:
            self.check(result)
            fields = range(self.pq.PQnfields(result))
            binary = [self.pq.PQftype(result, field) == 17 for field in fields]  # bytea; all others are integers.
            rows = Rows()
            for i in range(self.pq.PQntuples(result)):
                values = (self.pq.PQgetvalue(result, i, field) for field in fields)
                rows.append(tuple(bytes.fromhex(value[2:].decode()) if is_blob else int(value)
                                  for value, is_blob in zip(values, binary)))
            return rows
        finally:
            self.pq.PQclear(result)

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql, row)


def schema(engine):
    blob = "bytea" if engine == "postgres" else "BLOB"
    compact = "" if engine == "postgres" else " WITHOUT ROWID"
    return f"""CREATE TABLE players (player_id INTEGER PRIMARY KEY);
        CREATE TABLE private_temp_pack (player_id INTEGER NOT NULL REFERENCES players ON DELETE CASCADE,
            slot INTEGER NOT NULL CHECK(slot>=1), detail {blob} NOT NULL, PRIMARY KEY(player_id,slot)){compact};
        CREATE TABLE private_boxes (player_id INTEGER NOT NULL REFERENCES players, zone INTEGER NOT NULL,
            dynamic INTEGER NOT NULL, idx INTEGER NOT NULL, template INTEGER NOT NULL, data {blob},
            refresh INTEGER DEFAULT 0, claimed INTEGER DEFAULT 0, PRIMARY KEY(player_id,zone,dynamic,idx));
        CREATE TABLE realm_encounter_chest_channels (player INTEGER NOT NULL REFERENCES players ON DELETE CASCADE,
            idx INTEGER NOT NULL, channel INTEGER NOT NULL, expires INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(player,idx)){compact};"""


class Connections(local):
    def execute(self, sql, values=()):
        return self.current.execute(sql, values)

    def executemany(self, sql, rows):
        return self.current.executemany(sql, rows)


@contextmanager
def transaction(conn, engine):
    command = conn.query if engine == "postgres" else conn.execute
    command("BEGIN")
    try:
        yield
        command("COMMIT")
    except BaseException:
        command("ROLLBACK")
        raise


def measure(engine, filename, directory, pq, workers, operations, templates):
    from handlers.TreasureBoxPickup import Handler
    from network.msg_id import MsgId
    from private_request import flush_committed
    from proto import net_pb2 as pb
    from utils import db
    from utils.pb_create import make_item

    bind = db.conn
    started = []
    gate = Barrier(workers + 1, action=lambda: started.append(perf_counter_ns()))
    def connect():
        if engine == "postgres":
            return PgBag(pq, directory)
        return sqlite3.connect(filename, isolation_level=None, check_same_thread=False)

    with ExitStack() as scope:
        admin = scope.enter_context(closing(connect()))
        if engine == "sqlite":
            assert admin.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            admin.executescript("PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;" + schema(engine))
            assert admin.execute("PRAGMA synchronous").fetchone() == (2,)
            conns, lock = [admin] * workers, Lock()
        else:
            admin.query("DROP TABLE IF EXISTS realm_encounter_chest_channels,private_temp_pack,private_boxes,players;"
                        + schema(engine))
            assert admin.query("SELECT current_setting('synchronous_commit'), current_setting('fsync'), "
                               "current_setting('full_page_writes')") == [("on","on","on")]
            conns = [scope.enter_context(closing(connect())) for _ in range(workers)]
            lock = nullcontext()
        bind.current = admin
        counts = [len(range(i, operations, workers)) for i in range(workers)]
        with transaction(admin, engine):
            for pid, count in enumerate(counts, 1):
                admin.execute("INSERT INTO players VALUES(?)", (pid,))
                for slot, template in enumerate(templates, 1):
                    item = make_item(template, 1, pid)
                    item.pack_type = pb.ItemDetail.PackType_TempPack
                    item.main_item.temp_pack_index = slot
                    admin.execute("INSERT INTO private_temp_pack VALUES(?,?,?)", (pid, slot, item.SerializeToString()))
                for idx in range(count + 1):
                    chest = pb.TreasureBoxData(index=idx+1, box_id=3001, state=pb.TreasureBoxState_Open)
                    item = chest.rewards.add()
                    item.CopyFrom(make_item(templates[idx % len(templates)], 1 if idx < count else 300, pid))
                    item.pack_type = pb.ItemDetail.PackType_TempStorageArea
                    admin.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template,data) "
                                  "VALUES(?,100,1,?,3001,?)", (pid,idx+1,chest.SerializeToString()))
                    admin.execute("INSERT INTO realm_encounter_chest_channels VALUES(?,?,1,0)", (pid,idx+1))
        def run_role(i):
            conn, pid, count = conns[i], i+1, counts[i]
            bind.current = conn
            handler = Handler()
            peer = SimpleNamespace(player_id=pid, dungeon=[0], scene_id=100, channel_id=1, commit_callbacks=[])
            packets = []
            def send(msg_id, data, packet_id):
                packets.append((msg_id, data.SerializeToString(deterministic=True), packet_id))
            peer.send = send
            def pickup(index, inject=False):
                payload = pb.TreasureBoxPickupReq(box_type=1, box_index=index, pick_index=1).SerializeToString()
                packets.clear()
                try:
                    with lock, transaction(conn, engine):
                        handler.handle(peer, payload, index)
                        if inject:
                            raise InterruptedError("rollback before commit")
                except InterruptedError:
                    peer.commit_callbacks.clear()
                    packets.clear()
                    return
                flush_committed(peer)
                return tuple(packets)

            pickup(1, inject=True)  # A failed transaction must leave the same request retryable.
            digest = sha256()
            timings, repeats = [], []
            gate.wait()
            for n in range(1, count + 1):
                begin = perf_counter_ns()
                original = pickup(n)
                timings.append(perf_counter_ns()-begin)
                assert [msg for msg, _, _ in original] == [MsgId.PackNotice, MsgId.TreasureBoxPickupRsp]
                notice = pb.PackNotice.FromString(original[0][1])
                reply = pb.TreasureBoxPickupRsp.FromString(original[1][1])
                assert notice.is_clear_temp_pack and len(notice.items) == len(templates)
                assert reply.status == pb.StatusCode_OK and reply.items[0].main_item.base_item.num == 1
                digest.update(original[0][1])
                digest.update(original[1][1])
                if n % 5 == 1:
                    begin = perf_counter_ns()
                    replay = pickup(n)
                    repeats.append(perf_counter_ns()-begin)
                    assert replay == original[1:]  # No second inventory notice or grant.
            return timings, repeats, digest.digest(), pickup

        with ThreadPoolExecutor(workers) as pool:
            jobs = [pool.submit(run_role, i) for i in range(workers)]
            gate.wait(timeout=60)
            results = [job.result() for job in jobs]
            elapsed = (perf_counter_ns()-started[0])/1e9
        digest = sha256()
        for i, (_, _, proof, pickup) in enumerate(results):
            digest.update(proof)
            bind.current = conns[i]
            rejected = pickup(counts[i]+1)
            assert len(rejected) == 1 and pb.TreasureBoxPickupRsp.FromString(rejected[0][1]).status == pb.StatusCode_Temp_Pack_Is_Full
            digest.update(rejected[0][1])
    with closing(connect()) as verifier:
        for pid, count in enumerate(counts, 1):
            rows = list(verifier.execute("SELECT slot,detail FROM private_temp_pack WHERE player_id=? ORDER BY slot", (pid,)))
            assert len(rows) == len(templates)
            for slot, blob in rows:
                item = pb.ItemDetail.FromString(blob).main_item
                assert item.item_id == templates[slot-1] and item.temp_pack_index == slot
                assert item.base_item.num == 1 + len(range(slot-1, count, len(templates)))
                digest.update(blob)
            boxes = list(verifier.execute("SELECT idx,data,claimed FROM private_boxes WHERE player_id=? ORDER BY idx", (pid,)))
            assert len(boxes) == count+1
            for idx, blob, claimed in boxes:
                assert claimed == int(idx <= count) and len(pb.TreasureBoxData.FromString(blob).rewards) == 1-claimed
                digest.update(blob)
    latencies = sorted(t for row in results for t in row[0])
    duplicates = sorted(t for row in results for t in row[1])
    return dict(accepted=operations, duplicates=len(duplicates), accepted_per_s=round(operations/elapsed, 1),
                p50_ms=round(median(latencies)/1e6,3), p95_ms=round(latencies[ceil(.95*len(latencies))-1]/1e6,3),
                replay_p95_ms=round(duplicates[ceil(.95*len(duplicates))-1]/1e6,3), sha256=digest.hexdigest())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pg-bin", type=Path, required=True)
    p.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1]/"OverField-Server")
    p.add_argument("--workers", nargs="+", type=int, default=[1,8])
    p.add_argument("--requests", type=int, default=240)
    p.add_argument("--rounds", type=int, default=3)
    args = p.parse_args()
    if not (1 <= min(args.workers) <= max(args.workers) <= min(80,args.requests)
            and args.rounds >= 1 and ceil(args.requests/min(args.workers)) <= 270):
        p.error("select 1–80 workers, at least one request per worker, up to 270 awards per bag")
    server = args.server.resolve()
    sys.path[:0] = [str(server/path) for path in ("app","app/upstream","vendor/common","vendor/linux-x86_64")]
    from utils import db, res_loader
    res_loader.init(server/"resources")
    templates = sorted(t for t,row in res_loader.res.index("Item","item").items()
                       if row.get("new_bag_item_tag") == 8 and row.get("stack_count") == 10)[:30]
    assert len(templates) == 30
    db.conn = Connections()
    for key in tuple(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    os.environ["PGOPTIONS"] = "-c client_min_messages=warning"
    pq = pg_library()
    with TemporaryDirectory(dir="/var/tmp", prefix="of-native-bag-") as name:
        root = Path(name)
        with postgres(root, args.pg_bin) as directory:
            with closing(PgConnection(pq,directory)) as conn:
                print(json.dumps(dict(postgres=conn.query("SHOW server_version")[0][0], sqlite=sqlite3.sqlite_version,
                                      sqlite_wal_full=True, pg_sync_fsync_full_page_writes=True)), flush=True)
            for workers in args.workers:
                proof = None
                samples = {"sqlite": [], "postgres": []}
                for n in range(args.rounds):
                    for engine in (("sqlite","postgres") if n%2 == 0 else ("postgres","sqlite")):
                        result = measure(engine, root/f"bag-{workers}-{n}.db", directory,pq,workers,args.requests,templates)
                        assert proof is None or proof == result["sha256"]
                        proof = result["sha256"]
                        samples[engine].append(result)
                for engine, rows in samples.items():
                    print(json.dumps(dict(engine=engine, workers=workers, runs=rows, medians={
                        k:median(r[k] for r in rows) for k in ("accepted_per_s","p50_ms","p95_ms","replay_p95_ms")})),flush=True)


if __name__ == "__main__":
    main()
