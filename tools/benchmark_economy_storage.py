"""Compare durable synthetic game settlements on Linux using SQLite and a temporary PostgreSQL.

Run as an ordinary user with PostgreSQL binaries, libpq and writable disk-backed /var/tmp.
No existing cluster or role is used. Timings cover a wallet debit, reward credit,
reward ledger and idempotency receipt. They exclude the game server, clients and networking
outside the local Unix socket. PostgreSQL executes one function call per settlement.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import ctypes
from ctypes.util import find_library
import json
from math import ceil
import os
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from time import perf_counter_ns


DDL = """
CREATE TABLE wallets (player INTEGER PRIMARY KEY, coins INTEGER NOT NULL CHECK(coins>=0),
                      rewards INTEGER NOT NULL DEFAULT 0);
CREATE TABLE receipts (request_id INTEGER PRIMARY KEY, player INTEGER NOT NULL REFERENCES wallets);
CREATE TABLE ledger (request_id INTEGER PRIMARY KEY REFERENCES receipts, quantity INTEGER NOT NULL);
"""
CHARGE = "UPDATE wallets SET coins=coins-3,rewards=rewards+2 WHERE player=? AND coins>=3"
PG_FUNCTION = """
CREATE OR REPLACE FUNCTION settle(rid integer, pid integer) RETURNS integer LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO receipts VALUES(rid,pid) ON CONFLICT DO NOTHING;
    IF NOT FOUND THEN RETURN 0; END IF;
    UPDATE wallets SET coins=coins-3,rewards=rewards+2 WHERE player=pid AND coins>=3;
    IF NOT FOUND THEN
        DELETE FROM receipts WHERE request_id=rid;
        RETURN -1;
    END IF;
    INSERT INTO ledger VALUES(rid,2);
    RETURN 1;
END $$;
"""


def libpq():
    # Only libpq is needed, including on hosts without a Python PostgreSQL package.
    library = ctypes.CDLL(find_library("pq") or "libpq.so.5")
    ptr, string, integer = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int
    for name, result, args in (
        ("PQconnectdb", ptr, [string]), ("PQstatus", integer, [ptr]), ("PQfinish", None, [ptr]),
        ("PQerrorMessage", string, [ptr]), ("PQexec", ptr, [ptr, string]), ("PQclear", None, [ptr]),
        ("PQresultStatus", integer, [ptr]), ("PQntuples", integer, [ptr]), ("PQnfields", integer, [ptr]),
        ("PQgetvalue", string, [ptr, integer, integer]),
    ):
        function = getattr(library, name)
        function.argtypes, function.restype = args, result
    return library


class PgConnection:
    def __init__(self, pq, socket_dir):
        self.pq = pq
        self.conn = pq.PQconnectdb(f"host={socket_dir} port=5432 user=bench dbname=postgres connect_timeout=5".encode())
        if not self.conn or pq.PQstatus(self.conn) != 0:
            message = pq.PQerrorMessage(self.conn).decode() if self.conn else "libpq connection failed"
            self.close()
            raise RuntimeError(message)

    def close(self):
        if self.conn:
            self.pq.PQfinish(self.conn)
            self.conn = None

    def query(self, sql):
        result = self.pq.PQexec(self.conn, sql.encode())
        try:
            if not result or self.pq.PQresultStatus(result) not in (1, 2):  # COMMAND_OK, TUPLES_OK
                raise RuntimeError(self.pq.PQerrorMessage(self.conn).decode())
            return [tuple(self.pq.PQgetvalue(result, i, j).decode() for j in range(self.pq.PQnfields(result)))
                    for i in range(self.pq.PQntuples(result))]
        finally:
            if result:
                self.pq.PQclear(result)


@contextmanager
def postgres(root, binaries):
    socket_dir, cluster = root / "socket", root / "pgdata"
    socket_dir.mkdir(mode=0o700)
    def run(*args):
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
    run(binaries / "initdb", "-D", cluster, "--no-locale", "-E", "UTF8", "-A", "trust", "-U", "bench")
    ctl = (binaries / "pg_ctl", "-w", "-D", cluster)
    options = f"-h '' -k {socket_dir} -p 5432 -c fsync=on -c synchronous_commit=on -c full_page_writes=on"
    run(*ctl, "-l", root / "postgres.log", "-o", options, "start")
    try:
        yield socket_dir
    finally:
        run(*ctl, "-m", "fast", "stop")


def sqlite_settle(conn, lock, rid, player):
    with lock, conn:
        if not conn.execute("INSERT INTO receipts VALUES(?,?) ON CONFLICT DO NOTHING", (rid, player)).rowcount:
            return 0
        if not conn.execute(CHARGE, (player,)).rowcount:
            conn.execute("DELETE FROM receipts WHERE request_id=?", (rid,))
            return -1
        conn.execute("INSERT INTO ledger VALUES(?,2)", (rid,))
        return 1


def measure(engine, filename, socket_dir, pq, workers, requests, hot):
    players = 1 if hot else workers
    expected = [len(range(i, requests, players)) for i in range(players)]
    start = Barrier(workers + 1)
    with ExitStack() as stack:
        if engine == "sqlite":
            conn = stack.enter_context(closing(sqlite3.connect(filename, check_same_thread=False)))
            assert conn.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA foreign_keys=ON")
            assert conn.execute("PRAGMA synchronous").fetchone() == (2,)
            conn.executescript(DDL)
            with conn:
                conn.executemany("INSERT INTO wallets(player,coins) VALUES(?,?)",
                                 ((i, count*3) for i, count in enumerate(expected)))
            lock = Lock()
            def settle(worker, rid, player):
                return sqlite_settle(conn, lock, rid, player)
        else:
            sessions = [stack.enter_context(closing(PgConnection(pq, socket_dir))) for _ in range(workers)]
            admin = sessions[0]
            assert admin.query("SELECT current_setting('fsync'),current_setting('synchronous_commit'),"
                               "current_setting('full_page_writes')") == [("on", "on", "on")]
            admin.query("DROP TABLE IF EXISTS ledger,receipts,wallets;" + DDL + PG_FUNCTION)
            values = ",".join(f"({i},{count*3})" for i, count in enumerate(expected))
            admin.query("INSERT INTO wallets(player,coins) VALUES" + values)
            def settle(worker, rid, player):
                return int(sessions[worker].query(f"SELECT settle({rid},{player})")[0][0])

        def worker(index):
            player = 0 if hot else index
            timings = []
            start.wait()
            for rid in range(index, requests, workers):
                for result in ((1, 0) if rid % 5 == 0 else (1,)):
                    before = perf_counter_ns()
                    actual = settle(index, rid, player)
                    timings.append(perf_counter_ns() - before)
                    if result != actual:
                        raise AssertionError((engine, rid, actual, result))
            return timings

        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = [pool.submit(worker, i) for i in range(workers)]
            before = perf_counter_ns()
            start.wait()
            chunks = [job.result() for job in jobs]
            seconds = (perf_counter_ns() - before) / 1e9
        assert settle(0, requests, 0) == -1  # Empty wallet must leave no receipt or reward.

    # Reopen a new connection after ACK. Check every operation's player, credit, receipt and balance.
    if engine == "sqlite":
        verifier = closing(sqlite3.connect(filename))
    else:
        verifier = closing(PgConnection(pq, socket_dir))
    with verifier as conn:
        query = conn.execute if engine == "sqlite" else conn.query
        wallets = [tuple(map(int, row)) for row in query("SELECT player,coins,rewards FROM wallets ORDER BY player")]
        assert wallets == [(i, 0, count * 2) for i, count in enumerate(expected)]
        assert int(next(iter(query("SELECT count(*) FROM receipts")))[0]) == requests
        assert int(next(iter(query("SELECT count(*) FROM ledger")))[0]) == requests
        ledger = query("SELECT request_id,player,quantity FROM receipts JOIN ledger USING(request_id) ORDER BY request_id")
        assert [tuple(map(int, row)) for row in ledger] == [(rid, rid % players, 2) for rid in range(requests)]
    timings = sorted(t for chunk in chunks for t in chunk)
    return dict(accepted=requests, duplicates=len(timings)-requests,
                accepted_per_s=round(requests/seconds, 1),
                p95_operation_ms=round(timings[ceil(.95*len(timings))-1]/1e6, 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", type=Path, required=True, help="Directory containing initdb and pg_ctl")
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 8])
    parser.add_argument("--requests", type=int, default=1000, help="Unique purchases per scenario")
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if not 1 <= min(args.workers) <= max(args.workers) <= min(args.requests, 80) or args.rounds < 1:
        parser.error("require 1..80 workers, at least one request per worker and at least one round")
    for key in tuple(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    os.environ["PGOPTIONS"] = "-c client_min_messages=warning"
    pq = libpq()
    with TemporaryDirectory(prefix="of-economy-", dir="/var/tmp") as name:
        root = Path(name)
        with postgres(root, args.pg_bin) as socket_dir:
            with closing(PgConnection(pq, socket_dir)) as conn:
                version = conn.query("SHOW server_version")[0][0]
            print(json.dumps({"postgres": version, "sqlite": sqlite3.sqlite_version,
                              "sqlite_journal_mode": "WAL", "sqlite_synchronous": "FULL",
                              "pg_fsync": "on", "pg_synchronous_commit": "on", "pg_full_page_writes": "on",
                              "requests": args.requests, "rounds": args.rounds}), flush=True)
            for workers in dict.fromkeys(args.workers):
                for hot in ((False,) if workers == 1 else (False, True)):
                    samples = {"sqlite": [], "postgres": []}
                    for n in range(args.rounds):
                        for engine in (("sqlite", "postgres") if n % 2 == 0 else ("postgres", "sqlite")):
                            path = root / f"game-{workers}-{hot}-{n}.sqlite"
                            samples[engine].append(measure(engine, path, socket_dir, pq, workers, args.requests, hot))
                    for engine, rows in samples.items():
                        print(json.dumps(dict(engine=engine, workers=workers, wallet="shared" if hot else "independent",
                                              medians={key: median(row[key] for row in rows) for key in rows[0]},
                                              runs=rows)), flush=True)


if __name__ == "__main__":
    main()
