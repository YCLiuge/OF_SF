"""Compare a direct native GetWeapon handler with long-lived, UID-routed read workers.

All layouts share one indexed WAL fixture of real game roles from benchmark_sqlite_pragmas.
Child processes own read-only connections. IPC carries the role ID, request ID and native
protobuf bytes in, and the request ID and complete native protobuf bytes out. Timings run
from admission through receipt and exclude setup, warmup, gateway/TCP and SQLite writes.
The process layouts share one total in-flight budget divided equally among their shards.
This uses the Windows realm fixture. Its index is clean before reads start. Index repair,
changes during reads, socket scheduling and unadmitted queueing are outside the measurement.
"""
import argparse
from collections import deque
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import multiprocessing
from multiprocessing.connection import wait
from pathlib import Path
import random
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_crowded_movement import DEFAULT_SERVER, use_tree
from benchmark_mixed_gameplay import percentiles
from benchmark_sqlite_pragmas import seed_state


@contextmanager
def read_handler(database):
    from handlers.GetWeapon import Handler
    from network.msg_id import MsgId
    from utils import db

    # This process executes exactly one handler at a time on its own connection.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, isolation_level=None)) as conn:
        if conn.execute("PRAGMA journal_mode").fetchone() != ("wal",):
            raise RuntimeError("Read workers require WAL")
        handler, previous = Handler(), db.conn
        db.conn = conn
        try:
            def handle(request, uid, body):
                def receive(kind, reply, packet):
                    if (kind, packet) != (MsgId.GetWeaponRsp, request):
                        raise ValueError("Unexpected native reply")
                    replies.append(reply.SerializeToString(deterministic=True))

                replies = []
                handler.handle(SimpleNamespace(player_id=uid, send=receive), body, request)
                wire, = replies
                return wire
            yield handle
        finally:
            db.conn = previous


def serve(server, database, shard, workers, pipe):
    use_tree(server, server)
    with pipe, read_handler(database) as handle:
        pipe.send(None)
        while (request := pipe.recv()) is not None:
            index, uid, body = request
            if uid % workers != shard:
                raise ValueError("Role was sent to the wrong worker")
            pipe.send((index, handle(index, uid, body)))


@contextmanager
def pool(server, database, count):
    ctx = multiprocessing.get_context("spawn")
    processes, pipes = [], []
    try:
        for shard in range(count):
            parent, child = ctx.Pipe()
            pipes.append(parent)
            proc = ctx.Process(target=serve, args=(server, database, shard, count, child))
            try:
                proc.start()
            finally:
                child.close()
            processes.append(proc)
        for pipe in pipes:
            if not pipe.poll(30) or pipe.recv() is not None:
                raise RuntimeError("Inventory worker failed to start")
        yield pipes
        for pipe in pipes:
            pipe.send(None)
        for proc in processes:
            proc.join(10)
            if proc.exitcode != 0:
                raise RuntimeError(f"Inventory worker exit status: {proc.exitcode}")
    finally:
        for pipe in pipes:
            pipe.close()
        for proc in processes:
            if proc.is_alive():
                proc.terminate()
            proc.join()
            proc.close()


def requests(database, roles, width, per_role):
    from proto import net_pb2 as pb

    rng, jobs, proof = random.Random(813), [], []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        # Derive a byte-for-byte oracle independently of the paged query, including
        # the role, instance ordering, count and end offset. Validate once per input.
        weapons = {}
        for uid in roles:
            items = conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id", (uid,))
            records = (pb.ItemDetail.FromString(raw).main_item for raw, in items)
            weapons[uid] = [item.weapon for item in records if item.HasField("weapon")]
    for _ in range(per_role):
        for uid in roles:
            items = weapons[uid]
            start = rng.randrange(len(items) - width + 1)
            end = start + width
            body = pb.GetWeaponReq(start_index=start, end_index=end).SerializeToString()
            reply = pb.GetWeaponRsp(status=pb.StatusCode_OK, total_num=len(items), end_index=end,
                                    weapons=items[start:end]).SerializeToString(deterministic=True)
            index = len(jobs)
            jobs.append((index, uid, body))
            proof.append(sha256(reply).digest())
    return jobs, proof


def sample(jobs, proof, pipes, handle, cap):
    started, duration, actual = {}, [0] * len(jobs), [None] * len(jobs)
    payload_bytes = 0
    def record(index, wire):
        nonlocal payload_bytes
        duration[index] = perf_counter_ns() - started.pop(index)
        actual[index] = sha256(wire).digest()
        payload_bytes += len(wire)

    if not pipes:
        begin = perf_counter_ns()
        for job in jobs:
            started[job[0]] = perf_counter_ns()
            record(job[0], handle(*job))
    else:
        queues = {pipe: deque() for pipe in pipes}
        for job in jobs:
            queues[pipes[job[1] % len(pipes)]].append(job)
        pending = {pipe: 0 for pipe in pipes}
        def issue(pipe):
            while queues[pipe] and pending[pipe] < cap:
                job = queues[pipe].popleft()
                started[job[0]] = perf_counter_ns()
                pipe.send(job)
                pending[pipe] += 1

        begin = perf_counter_ns()
        for pipe in pipes:
            issue(pipe)
        while started:
            ready = wait([pipe for pipe, count in pending.items() if count], timeout=30)
            if not ready:
                raise RuntimeError("Inventory worker did not reply")
            for pipe in ready:
                index, wire = pipe.recv()
                record(index, wire)
                pending[pipe] -= 1
                issue(pipe)
    elapsed = (perf_counter_ns() - begin) / 1e9
    if actual != proof:
        raise ValueError("One or more indexed native pages differed from the request oracle")
    return dict(requests=len(jobs), reply_bytes=payload_bytes, requests_per_s=round(len(jobs) / elapsed, 1),
                elapsed_s=round(elapsed, 4),
                latency_ms=percentiles(duration), sha256=sha256(b"".join(actual)).hexdigest())


def run(args):
    server = args.server.resolve()
    use_tree(server, server)
    def page_code():
        files = ("handlers/GetWeapon.py", "private_inventory.py", "utils/inventory_index.py", "proto/net_pb2.py")
        return sha256(b"".join((server / "app/upstream" / name).read_bytes() for name in files)).hexdigest()

    source = page_code()
    with TemporaryDirectory(prefix="of-inventory-workers-") as folder:
        root = Path(folder)
        seed_state(server, root / "state", args.roles, args.gear)
        database = root / "state/game.sqlite"
        with closing(sqlite3.connect(database)) as authority, read_handler(database) as handle:
            roles = [uid for uid, in authority.execute("SELECT player_id FROM private_slots ORDER BY player_id")]
            if len(roles) != args.roles:
                raise ValueError("Seed did not create every requested role")
            workloads = {width: requests(database, roles, width, args.pages) for width in args.widths}
            print(json.dumps(dict(page_source_sha256=source, sqlite=sqlite3.sqlite_version,
                                  python=sys.version.split()[0], journal_mode="wal")), flush=True)
            for trial in range(args.runs):
                for count in (args.workers if trial % 2 == 0 else reversed(args.workers)):
                    cap = args.inflight // count if count else 1
                    with pool(server, database, count) as pipes:
                        for width, (jobs, proof) in workloads.items():
                            warm = min(len(jobs), args.roles * 2)
                            sample(jobs[:warm], proof[:warm], pipes, handle, cap)
                            row = sample(jobs, proof, pipes, handle, cap)
                            print(json.dumps(dict(run=trial+1, workers=count, roles=args.roles, page_width=width,
                                                  max_pending_per_worker=cap, **row)), flush=True)
    if page_code() != source:
        raise RuntimeError("Inventory page code changed during the comparison")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--server", type=Path, default=DEFAULT_SERVER)
    cli.add_argument("--roles", type=int, default=12)
    cli.add_argument("--gear", type=int, default=512, help="Additional indexed weapons per role")
    cli.add_argument("--widths", type=int, nargs="+", default=[4, 256])
    cli.add_argument("--pages", type=int, default=64, help="Requests per role per page width")
    cli.add_argument("--workers", type=int, nargs="+", choices=(0, 1, 2, 4), default=[0, 1, 2, 4])
    cli.add_argument("--runs", type=int, default=3)
    cli.add_argument("--inflight", type=int, default=16, help="Total work admitted to the process pool")
    args = cli.parse_args()
    if min(args.pages, args.runs, *args.widths) <= 0 or not 1 <= args.roles <= 512 or max(args.widths) > args.gear:
        cli.error("Select positive trial sizes, 1–512 roles and page widths within the seeded gear count")
    if not 1 <= args.inflight <= 32 or any(n and args.inflight % n for n in args.workers):
        cli.error("The in-flight budget must be 1–32 and divisible by each worker count")
    run(args)
