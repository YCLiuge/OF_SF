"""Measure native latency, lock occupancy and durable writes in a disposable realm.

Occupancy uses wall time from barrier release to the last matched reply. Each lock's
held and unheld times partition the window independently. Locks can overlap, and
COMMIT is inside the write transaction. Unoccupied time includes all other work and
idle time. A FULL WAL COMMIT includes SQLite, filesystem sync and scheduling. Slower
storage can increase both COMMIT and write-lock occupancy at the same offered load.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic, perf_counter_ns, sleep
from unittest.mock import patch


class TimedLock:
    def __init__(self, lock):
        self.lock = lock
        self.wait = []

    def __enter__(self):
        before = perf_counter_ns()
        self.lock.acquire()
        self.wait.append(perf_counter_ns() - before)
        return self

    def __exit__(self, *exc):
        self.lock.release()

    def acquire(self):
        self.__enter__()
        return True

    def release(self):
        self.lock.release()


class DomainLock:
    def __init__(self, lock):
        self.lock = lock
        self.waits = []
        self.holds = []
        self.depth = 0
        self.acquired = 0

    def acquire(self, blocking=True):
        before = perf_counter_ns()
        if not self.lock.acquire(blocking):
            return False
        acquired = perf_counter_ns()
        self.waits.append((before, acquired))
        if not self.depth:
            self.acquired = acquired
        self.depth += 1
        return True

    def release(self):
        self.depth -= 1
        if not self.depth:
            self.holds.append((self.acquired, perf_counter_ns()))
        self.lock.release()

    __enter__ = acquire

    def __exit__(self, *exc):
        self.release()


def measure_locks(host, instruments):
    if not hasattr(host, "storage_lock"):
        shared = DomainLock(host.lock)
        instruments.enter_context(patch.object(host, "lock", shared))
        return {"gameplay": shared}
    storage, scene = DomainLock(host.storage_lock), DomainLock(host.scene_lock)
    combined = type(host.lock)(storage, scene)
    instruments.enter_context(patch.object(host, "storage_lock", storage))
    instruments.enter_context(patch.object(host, "scene_lock", scene))
    instruments.enter_context(patch.object(host, "lock", combined))
    return {"storage": storage, "scene": scene}


@lru_cache(maxsize=256)
def write_kind(sql):
    statement = " ".join(sql.lower().split())
    starts_transaction = statement.startswith(("insert ", "replace ", "update ", "delete ", "begin", "savepoint "))
    profile = statement.startswith(("update private_archive set value", "insert into private_archive(",
                                    "update players set head=", "update players set sign="))
    return starts_transaction, profile


class TimedConnection:
    """Bracket SQLite's first implicit BEGIN and record only successful transaction commits."""
    def __init__(self, connection):
        self.connection = connection
        self.commits = []
        self.commit_ends = []
        self.transactions = []
        self.begin_bounds = None
        self.profile_rows = 0

    def __getattr__(self, key):
        return getattr(self.connection, key)

    def __enter__(self):
        self.connection.__enter__()
        return self

    def install(self, db, instruments):
        # The upstream helpers keep a second reference to the same sqlite3.Connection.
        if db.db._conn is not self.connection:
            raise RuntimeError("Unexpected upstream SQLite connection")
        instruments.enter_context(patch.object(db.db, "_conn", self))
        instruments.enter_context(patch.object(db, "conn", self))

    def execute(self, sql, parameters=()):
        return self._execute(self.connection.execute, sql, parameters)

    def executemany(self, sql, parameters):
        return self._execute(self.connection.executemany, sql, parameters)

    def _execute(self, method, sql, parameters):
        may_begin, profile = write_kind(sql)
        if may_begin and self.begin_bounds is None and not self.connection.in_transaction:
            before = perf_counter_ns()
            cursor = method(sql, parameters)
            if self.connection.in_transaction:
                self.begin_bounds = (before, perf_counter_ns())
        else:
            cursor = method(sql, parameters)
        if profile:
            # sqlite rowcount excludes the benchmark's AFTER triggers and no-op UPDATE WHERE 0.
            self.profile_rows += cursor.rowcount
        return cursor

    def __exit__(self, kind, value, trace):
        if not self.connection.in_transaction:
            return self.connection.__exit__(kind, value, trace)
        before = perf_counter_ns()
        try:
            result = self.connection.__exit__(kind, value, trace)
            end = perf_counter_ns()
        finally:
            bounds, count = self.begin_bounds, self.profile_rows
            self.begin_bounds, self.profile_rows = None, 0
        if kind is not None:
            return result
        self.commits.append(end - before)
        self.commit_ends.append(end)
        self.transactions.append((bounds, before, end, count))
        return result

    def audit_profile_writes(self, first_player, instruments):
        """Tag actual row changes with their enclosing COMMIT on the disposable database."""
        from private_archive import get_value
        get_value(first_player, "latency")  # Older server versions create this table lazily.
        if self.connection.execute("PRAGMA synchronous").fetchone()[0] < 2:
            raise RuntimeError("Profile benchmark requires durable FULL or EXTRA synchronization")
        self.connection.create_function("bench_commit_id", 0, lambda: len(self.commits))
        instruments.callback(self.connection.create_function, "bench_commit_id", 0, None)
        self.connection.execute("CREATE TABLE bench_profile_audit(commit_id INTEGER, player INTEGER, field TEXT, value)")
        for event, table, column, condition in (
                ("INSERT", "private_archive", "value", "WHEN NEW.key='latency'"),
                ("UPDATE OF value", "private_archive", "value", "WHEN NEW.key='latency'"),
                ("UPDATE OF head", "players", "head", ""),
                ("UPDATE OF sign", "players", "sign", "")):
            name = event.split()[0].lower() + "_" + column
            self.connection.execute(f"""CREATE TEMP TRIGGER bench_{name} AFTER {event} ON main.{table} {condition}
                BEGIN INSERT INTO bench_profile_audit VALUES(bench_commit_id(), NEW.player_id, '{column}', NEW.{column}); END""")
            instruments.callback(self.connection.execute, f"DROP TRIGGER temp.bench_{name}")

    def verify_profile_writes(self, reader, replies):
        """Match every acknowledged write to an independently visible row and a prior successful COMMIT."""
        actual = defaultdict(list)
        batches = Counter()
        for batch, player, field, value in reader.execute("SELECT * FROM bench_profile_audit ORDER BY rowid"):
            actual[player].append((batch, field, value))
            batches[batch] += 1
        if actual.keys() != replies.keys():
            raise RuntimeError("Profile audit players differ from acknowledged players")
        for player, acknowledgements in replies.items():
            if len(actual[player]) != len(acknowledgements):
                raise RuntimeError(f"Missing or additional profile writes for {player}")
            for (batch, field, value), (expected_field, expected_value, received) in zip(actual[player], acknowledgements):
                if (field, value) != (expected_field, expected_value):
                    raise RuntimeError(f"Persisted profile write differs for {player}: {field}={value!r}")
                if not 0 <= batch < len(self.commit_ends) or self.commit_ends[batch] > received:
                    raise RuntimeError(f"Profile response preceded its durable COMMIT for {player} ({field})")
        return {"writes": sum(batches.values()), "commits": len(batches), "largest_batch": max(batches.values()),
                "multi_write_commits": sum(size > 1 for size in batches.values())}


def stats(values):
    ordered = sorted(values)
    def percentile(q):
        return round(ordered[math.ceil(q * len(ordered)) - 1] / 1_000_000, 3) if ordered else None
    return {"count": len(ordered), "p50_ms": percentile(.5), "p95_ms": percentile(.95)}


def measure_window(start, end, meters, connection):
    """Clip occupancy to the closed-loop run, including any background write crossing its boundary."""
    wall = end - start
    def overlap(left, right):
        return max(0, min(right, end) - max(left, start))

    def fraction(duration):
        return {"ms": round(duration / 1e6, 4), "pct_wall": round(100 * duration / wall, 3)}

    domains, waits = {}, {}
    for name, meter in meters.items():
        held = sum(overlap(left, right) for left, right in meter.holds)
        waits[name] = [overlap(left, right) for left, right in meter.waits if left <= end and right >= start]
        domains[name] = {"held": fraction(held), "unheld": fraction(wall - held),
                         "wait_thread_ms": round(sum(waits[name]) / 1e6, 4)}

    lower = upper = commit_wall = 0
    commits, batch_sizes = [], []
    for bounds, commit_start, finished, rows in connection.transactions:
        if finished < start:
            continue
        if bounds is None:
            raise RuntimeError("Unobserved SQLite BEGIN, cannot determine write-transaction occupancy")
        before_begin, after_begin = bounds
        if before_begin > end:
            continue
        lower += overlap(after_begin, finished)
        upper += overlap(before_begin, finished)
        commit_wall += overlap(commit_start, finished)
        if finished <= end:
            commits.append(finished - commit_start)
            if rows:
                batch_sizes.append(rows)
    workload = {
        "wall_ms": round(wall / 1e6, 4),
        "locks": domains,
        "sqlite": {
            "transaction_lower": fraction(lower), "transaction_upper": fraction(upper),
            "commit": fraction(commit_wall),
            "outside_transaction_lower": fraction(wall - upper), "outside_transaction_upper": fraction(wall - lower),
            "commit_pct_of_transaction_lower": round(100 * commit_wall / upper, 3) if upper else None,
            "commit_pct_of_transaction_upper": round(100 * commit_wall / lower, 3) if lower else None,
            "completed_commits": len(commits),
        },
        "profile_writes": {"writes": sum(batch_sizes), "commits": len(batch_sizes),
                           "largest_batch": max(batch_sizes, default=0),
                           "multi_write_commits": sum(size > 1 for size in batch_sizes)},
    }
    return workload, waits, commits


def run(server, clients, rounds, configured_limit):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / p) for p in ("app", "app/upstream", "tests", "vendor/common", "vendor/" + platform)]
    from local_game_service import LocalGameService, MsgId, pb
    from local_identity import LocalIdentity
    from realm_rules import configure
    from test_game_archive import request
    from test_game_realm import login, join
    from utils import db

    with TemporaryDirectory(prefix="of-connection-bench-") as tmp:
        root = Path(tmp)
        if configured_limit:
            configure(root, {"game_connections": configured_limit})
        identity = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(identity, root, server / "resources", port=0)
        host.start()
        try:
            with ExitStack() as sockets, ExitStack() as instruments:
                peers = []
                for i in range(clients):
                    profile = identity.create_profile("Bench" + str(i))
                    sock, _, uid = login(host.port, identity.issue_ticket(*profile))
                    sockets.enter_context(sock)
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    join(sock)
                    peers.append((sock, uid))
                original_lock = host.lock
                conn = TimedConnection(db.conn)
                replies = {uid: [] for _, uid in peers}
                start_ns = 0
                def begin_load():
                    nonlocal start_ns
                    start_ns = perf_counter_ns()
                barrier = Barrier(clients, action=begin_load)
                def worker(i):
                    sock, uid = peers[i]
                    digest = hashlib.sha256()
                    timings = []
                    barrier.wait(timeout=30)
                    for step in range(rounds):
                        key = "latency"
                        val = f"{uid}-{step}"
                        payload = pb.SetArchiveInfoReq(key=key, value=val)
                        before = perf_counter_ns()
                        rsp = request(sock, MsgId.SetArchiveInfoReq, MsgId.SetArchiveInfoRsp,
                                      payload, pb.SetArchiveInfoRsp, step + 20)
                        received = perf_counter_ns()
                        timings.append(received - before)
                        if (rsp.status, rsp.key, rsp.value) != (pb.StatusCode_OK, key, val):
                            raise RuntimeError("Native archive response differs")
                        digest.update(rsp.SerializeToString())
                        replies[uid].append(("value", val, received))
                    return timings, digest.hexdigest()
                with original_lock:
                    conn.audit_profile_writes(peers[0][1], instruments)
                    meters = measure_locks(host, instruments)
                    conn.install(db, instruments)
                try:
                    with ThreadPoolExecutor(max_workers=clients) as pool:
                        outcomes = list(pool.map(worker, range(clients)))
                finally:
                    # The underlying lock is the same one used by existing session conditions.
                    with original_lock:
                        instruments.close()
                end_ns = max(events[-1][2] for events in replies.values())
                occupancy, waits, commits = measure_window(start_ns, end_ns, meters, conn)
                if not hasattr(host, "profile_writes") and len(commits) != clients * rounds:
                    raise RuntimeError("Expected one durable commit per archive write")
                before_close = perf_counter_ns()
            deadline = monotonic() + 10
            while True:
                with host.connections_lock:
                    if not host.connections:
                        break
                if monotonic() > deadline:
                    raise RuntimeError("Slots were not released on logout")
                sleep(.001)
            close_ms = round((perf_counter_ns() - before_close) / 1_000_000, 3)
        finally:
            host.stop()
        with closing(sqlite3.connect(root / "game.sqlite")) as saved:
            profile_audit = conn.verify_profile_writes(saved, replies)
            if occupancy["profile_writes"] != profile_audit:
                raise RuntimeError("Affected SQLite rows and durable profile audit differ")
            rows = saved.execute("SELECT player_id,value FROM private_archive WHERE key='latency' ORDER BY player_id").fetchall()
            if rows != sorted((uid, f"{uid}-{rounds-1}") for _,uid in peers):
                raise RuntimeError("Persisted archive differs")
        all_waits = [duration for values in waits.values() for duration in values]
        return {"clients":clients, "requests":clients * rounds, "lock_wait":stats(all_waits), "profile_audit":profile_audit,
                "occupancy":occupancy, "sqlite_commit":stats(commits), "native_rtt":stats([t for times,_ in outcomes for t in times]),
                "logout_all_slots_ms":close_ms, "persisted_players":len(rows),
                "response_sha256":hashlib.sha256("".join(h for _,h in outcomes).encode()).hexdigest()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    cli.add_argument("--clients", type=int, default=8)
    cli.add_argument("--rounds", type=int, default=10)
    cli.add_argument("--limit", type=int, help="configure the disposable realm admission limit before launch")
    opts = cli.parse_args()
    if not 1 <= opts.clients <= (opts.limit or 24) or opts.rounds < 1:
        cli.error("Choose positive rounds and a client count within the realm limit")
    print(json.dumps(run(opts.server.resolve(), opts.clients, opts.rounds, opts.limit), sort_keys=True))
