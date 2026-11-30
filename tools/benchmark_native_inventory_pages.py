"""Replay checked native TCP inventory reads, equipment writes and plaza movement.

Example from OF_SF: python tools/benchmark_native_inventory_pages.py --server OLD
--server NEW --workers 0 4 --items-per-kind 1300 --widths 256 --steps 384 --rounds 3.
The seed is created once; every mode and round uses a private copy. The optional
--diagnostics flag instruments the server and should be run separately from timings.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
from time import monotonic, perf_counter_ns, sleep

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark_crowded_movement import DEFAULT_SERVER, use_tree
from benchmark_mixed_gameplay import percentiles


KINDS = ("weapon", "armor", "poster", "pet")
FIELDS = dict(zip(KINDS, ("weapons", "armors", "posters", "pets")))


def write_json(value):
    print(json.dumps(value), flush=True)


def serve(tree, assets, state, clients, diagnostics):
    use_tree(tree, assets)
    from local_game_service import LocalGameService
    from local_identity import LocalIdentity
    from realm_rules import configure

    configure(state, {"game_connections": clients})
    identity = LocalIdentity(state / "identity.sqlite3")
    role_file = state / "benchmark_roles.json"
    if not role_file.exists():
        role_file.write_text(json.dumps([identity.create_profile(f"Page{i}") for i in range(clients)]))
    roles = json.loads(role_file.read_text())
    host = LocalGameService(identity, state, assets / "resources", port=0)
    host.start()
    try:
        desired = int(os.environ["OF_INVENTORY_READ_WORKERS"])
        workers = getattr(host, "inventory_readers", None)
        shards = workers.shards if workers else []
        if len(shards) != desired:
            raise RuntimeError(f"Requested {desired} inventory workers, got {len(shards)}")
        deadline = monotonic() + 10
        while not all(s.ready for s in shards):
            if monotonic() >= deadline:
                raise RuntimeError("Inventory reader failed to start; check the server tree's vendor directories")
            sleep(.02)
        counts, by_player, guard = Counter(), defaultdict(Counter), Lock()
        if diagnostics and workers:
            original = host._read_worker_page

            def observed(*args):
                used = original(*args)
                result = "published" if used else "fallback"
                with guard:
                    counts[result] += 1
                    by_player[args[0].player_id][result] += 1
                return used

            host._read_worker_page = observed
        write_json([host.port, [identity.issue_ticket(*role) for role in roles]])
        for line in sys.stdin:
            if line.strip() != "counts":
                raise ValueError("Unexpected benchmark control command")
            with guard:
                write_json({"total": counts, "by_player": by_player})
                counts.clear()
                by_player.clear()
    finally:
        host.stop()


@contextmanager
def realm(tree, assets, state, clients, workers, diagnostics=False):
    cmd = [sys.executable, "-B", __file__, "_serve", str(tree), str(assets), str(state),
           str(clients), str(int(diagnostics))]
    env = dict(os.environ, OF_INVENTORY_READ_WORKERS=str(workers))
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True) as child:
        try:
            line = child.stdout.readline()
            if not line:
                raise RuntimeError(f"Native realm failed to start in {tree}")
            port, tickets = json.loads(line)
            with ExitStack() as scope:
                from test_game_realm import login, join_after_intro
                from test_native_chat import barrier

                peers = []
                for ticket in tickets:
                    sock, _, pid = login(port, ticket)
                    scope.enter_context(sock)
                    join_after_intro(sock)
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    peers.append(Peer(sock, pid))
                for peer in peers:
                    barrier(peer.sock)
                yield peers, child
        finally:
            child.stdin.close()
            try:
                code = child.wait(30)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
            if code:
                raise RuntimeError(f"Native realm exited with status {code}")


def template_systems(assets):
    result = {}
    for kind in KINDS:
        path = assets / "resources/data" / (kind.title() + ".json")
        records = json.loads(path.read_bytes())[kind]["datas"]
        result[kind] = {r["i_d"]: r.get("new_weapon_system_type", 0) for r in records}
    return result


def item_key(role, item_index=0):
    return 20_000_000 + role * 10_000 + item_index


def seed_items(conn, pids, templates, count, seed):
    from proto import net_pb2 as pb

    for role, pid in enumerate(pids):
        rows = []
        for n in range(count * 4):
            kind = KINDS[n % 4]
            ids = templates[kind]
            template = ids[(n // 4 + seed) % len(ids)]
            detail = pb.ItemDetail()
            detail.main_item.item_id = template
            item = getattr(detail.main_item, kind)
            item.instance_id = item_key(role, n)
            if "item_id" in item.DESCRIPTOR.fields_by_name:
                item.item_id = template
            if "level" in item.DESCRIPTOR.fields_by_name:
                item.level = (n + seed) % 7 + 1
            rows.append((pid, item.instance_id, detail.SerializeToString()))
        conn.executemany("INSERT INTO items_s(player_id,instance_id,item_detail_blob) VALUES (?,?,?)", rows)


@dataclass
class Request:
    kind: str
    frame: bytes
    response: int
    sequence: int
    expected: bytes | int


class Peer:
    def __init__(self, sock, pid):
        from network.msg_id import MsgId

        self.sock, self.pid = sock, pid
        self.moves = set()
        self.notices = []
        self.checked_replies = {getattr(MsgId, "Get" + k.title() + "Rsp") for k in KINDS} | {MsgId.LockEquipRsp}

    def call(self, request):
        from local_game_wire import receive
        from network.msg_id import MsgId
        from proto import net_pb2 as pb

        self.sock.sendall(request.frame)
        while True:
            header, body = receive(self.sock)
            if header.msg_id == MsgId.PlayerSceneSyncDataNotice:
                notice = pb.PlayerSceneSyncDataNotice.FromString(body)
                events = [(rec.player_id, char.pos.x) for rec in notice.data
                          for data in rec.data for char in data.char_recorder_data_lst]
                if len(events) != 1 or events[0] in self.moves:
                    raise AssertionError(f"Duplicate or invalid movement: {events}")
                self.moves.add(events[0])
                if request.kind == "move" and events[0][0] == self.pid:
                    assert events[0][1] == request.expected
                    return
            elif header.msg_id == MsgId.PackNotice:
                self.notices.append(pb.PackNotice.FromString(body))
            elif header.msg_id == request.response and header.packet_id == request.sequence:
                actual = pb.PlayerPingRsp.FromString(body).client_time_ms if request.kind == "ping" else body
                if actual != request.expected:
                    context = ""
                    if request.kind == "page":
                        kind = next(k for k in KINDS if getattr(MsgId, "Get" + k.title() + "Rsp") == header.msg_id)
                        parse = getattr(pb, "Get" + kind.title() + "Rsp").FromString
                        want, got = parse(request.expected), parse(body)
                        wanted, received = getattr(want, FIELDS[kind]), getattr(got, FIELDS[kind])
                        first = next((n for n, (a, b) in enumerate(zip(wanted, received)) if a != b), None)
                        context = (f" {kind}, expected/actual total {want.total_num}/{got.total_num},"
                                   f" length {len(wanted)}/{len(received)}, first difference {first}")
                        if first is not None:
                            context += f" ({wanted[first]} vs {received[first]})"
                    raise AssertionError(f"{request.kind} reply mismatch for player {self.pid}, packet {request.sequence}{context}")
                return
            elif header.msg_id in self.checked_replies:
                raise AssertionError(f"Unexpected or duplicate reply {header.msg_id} on packet {header.packet_id}")

    def fence(self):
        from local_game_wire import encode
        from network.msg_id import MsgId
        from proto import net_pb2 as pb

        seq = 7777
        req = pb.PlayerPingReq(client_time_ms=seq)
        frame = encode(MsgId.PlayerPingReq, req.SerializeToString(), seq)
        self.call(Request("ping", frame, MsgId.PlayerPingRsp, seq, seq))


class Inventory:
    def __init__(self, conn, pid, systems):
        from proto import net_pb2 as pb

        self.rows = defaultdict(list)
        for key, raw in conn.execute("SELECT instance_id,item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id", (pid,)):
            main = pb.ItemDetail.FromString(raw).main_item
            kind = main.WhichOneof("item")
            if kind in KINDS:
                item = getattr(main, kind)
                self.rows[kind, 0].append((key, item))
                system = systems[kind].get(main.item_id, 0)
                if system:
                    self.rows[kind, system].append((key, item))

    def page(self, kind, start, end, system, seq, flipped=None):
        from local_game_wire import encode
        from network.msg_id import MsgId
        from proto import net_pb2 as pb

        name = "Get" + kind.title()
        req = getattr(pb, name + "Req")(start_index=start, end_index=end)
        if system:
            req.weapon_system_type = system
        rsp = getattr(pb, name + "Rsp")()
        if end and start > end:
            rsp.status = pb.StatusCode_BAD_REQ
        else:
            items = self.rows[kind, system]
            window = items[start:end or None]
            rsp.status = pb.StatusCode_OK
            rsp.total_num, rsp.end_index = len(items), min(start, len(items)) + len(window)
            field = getattr(rsp, FIELDS[kind])
            for key, item in window:
                entry = field.add()
                entry.CopyFrom(item)
                if flipped and flipped[0] == key:
                    entry.is_lock = flipped[1]
        frame = encode(getattr(MsgId, name + "Req"), req.SerializeToString(), seq)
        return Request("page", frame, getattr(MsgId, name + "Rsp"), seq, rsp.SerializeToString())


def verify_before_timing(peers, inventories, conn, systems):
    from proto import net_pb2 as pb

    proof = hashlib.sha256()
    cases = 0

    def check(i, kind, start, end, system=0):
        nonlocal cases
        request = inventories[i].page(kind, start, end, system, 1000 + cases)
        peers[i].call(request)
        proof.update(request.expected)
        cases += 1

    for i in range(len(peers)):
        for kind in KINDS:
            for system in ((0, 1, 2, 99) if kind in ("weapon", "armor") else (0,)):
                for start, end in ((0, 0), (0, 20), (23, 43), (20, 20), (45, 30), (9000, 0)):
                    check(i, kind, start, end, system)
    owner = peers[0].pid
    key = item_key(0)
    raw, = conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? AND instance_id=?", (owner, key)).fetchone()
    item = pb.ItemDetail.FromString(raw)
    update = "UPDATE items_s SET item_detail_blob=? WHERE player_id=? AND instance_id=?"
    item.main_item.weapon.is_lock = True
    conn.execute(update, (item.SerializeToString(), owner, key))
    inventories[0] = Inventory(conn, owner, systems)
    check(0, "weapon", 0, 0)
    conn.execute("BEGIN IMMEDIATE")
    try:
        item.main_item.weapon.is_lock = False
        conn.execute(update, (item.SerializeToString(), owner, key))
        check(0, "weapon", 0, 256)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    inventories[0] = Inventory(conn, owner, systems)
    check(0, "weapon", 0, 256)
    for peer, inventory in zip(peers, inventories):
        peer.call(inventory.page("weapon", 0, 256, 0, 9000))
    return {"cases": cases, "expected_sha256": proof.hexdigest()}


def make_plans(peers, inventories, width, scenario, steps, seed, phase_index, short_page_percent=0):
    from local_game_wire import encode
    from network.msg_id import MsgId
    from proto import net_pb2 as pb

    moves, plans = set(), []
    count = len(peers)
    for role, (peer, inv) in enumerate(zip(peers, inventories)):
        row = []
        for n in range(steps):
            seq = 10000 + phase_index * steps + n
            page_width = 20 if (37 * n + 11 * role) % 100 < short_page_percent else width
            if scenario == "pure" or role < count // 2:
                kind = KINDS[(n + role) % 4]
                system = (1, 2, 0)[n % 3] if page_width == 20 and kind in ("weapon", "armor") else 0
                if len(inv.rows[kind, system]) < page_width:
                    system = 0
                available = len(inv.rows[kind, system])
                start = (23 * n + seed) % (available - page_width + 1)
                row.append(inv.page(kind, start, start + page_width, system, seq))
            elif role < 3 * count // 4:
                key = item_key(role)
                if n % 2 == 0:
                    req = pb.LockEquipReq(instance_id=key, equip_type=0)
                    rsp = pb.LockEquipRsp(status=pb.StatusCode_OK)
                    frame = encode(MsgId.LockEquipReq, req.SerializeToString(), seq)
                    row.append(Request("gear_write", frame, MsgId.LockEquipRsp, seq, rsp.SerializeToString()))
                else:
                    index = next(i for i, (k, _) in enumerate(inv.rows["weapon", 0]) if k == key)
                    row.append(inv.page("weapon", index, index + page_width, 0, seq, (key, n % 4 == 1)))
            else:
                # Player ID and per-phase position together uniquely identify every movement.
                mark = 50000 + phase_index * steps + n
                req = pb.PlayerSceneRecordReq()
                req.data.char_recorder_data_lst.add(char_id=101001).pos.x = mark
                moves.add((peer.pid, mark))
                frame = encode(MsgId.PlayerSceneRecordReq, req.SerializeToString(), seq)
                row.append(Request("move", frame, MsgId.PlayerSceneSyncDataNotice, 0, mark))
        plans.append(row)
    return plans, moves


def phase(peers, inventories, conn, width, scenario, phase_index, args):
    from proto import net_pb2 as pb

    plans, moves = make_plans(peers, inventories, width, scenario, args.steps, args.seed, phase_index,
                              args.short_page_percent)
    for peer in peers:
        peer.moves.clear()
        peer.notices.clear()
    start = 0

    def begin():
        nonlocal start
        start = perf_counter_ns()

    gate = Barrier(len(peers) + 1, action=begin)
    def play(i):
        latency, schedule_delay = defaultdict(list), []
        gate.wait()
        for n, request in enumerate(plans[i]):
            if args.rate:
                target = start + (n * len(peers) + i) * 1e9 / args.rate
                wait = (target - perf_counter_ns()) / 1e9
                if wait > 0:
                    sleep(wait)
            sent = perf_counter_ns()
            if args.rate:
                schedule_delay.append(max(0, sent - target))
            peers[i].call(request)
            end = perf_counter_ns()
            latency[request.kind].append(end - sent)
        return latency, schedule_delay, end

    with ThreadPoolExecutor(len(peers)) as pool:
        jobs = [pool.submit(play, i) for i in range(len(peers))]
        gate.wait()
        outcomes = [f.result() for f in jobs]
    wall = (max(end for _, _, end in outcomes) - start) / 1e9
    latency, delays = defaultdict(list), []
    for data, scheduled, _ in outcomes:
        for kind, values in data.items():
            latency[kind].extend(values)
        delays.extend(scheduled)
    proof = hashlib.sha256()
    for i, (peer, row) in enumerate(zip(peers, plans)):
        peer.fence()
        assert peer.moves == moves, (peer.pid, len(peer.moves), len(moves))
        writes = sum(req.kind == "gear_write" for req in row)
        assert len(peer.notices) == writes, (peer.pid, len(peer.notices), writes)
        if writes:
            for n, notice in enumerate(peer.notices):
                assert notice.status == pb.StatusCode_OK and len(notice.items) == 1
                weapon = notice.items[0].main_item.weapon
                assert weapon.instance_id == item_key(i) and weapon.is_lock == (n % 2 == 0)
            raw, = conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? AND instance_id=?",
                                (peer.pid, item_key(i))).fetchone()
            assert not pb.ItemDetail.FromString(raw).main_item.weapon.is_lock
        for req in row:
            proof.update(req.expected if isinstance(req.expected, bytes) else str(req.expected).encode())
    result = {"wall_ms": round(1000 * wall, 3), "ops_s": round(len(peers) * args.steps / wall, 2),
              "rtt_ms": {k: percentiles(v) for k, v in latency.items()}, "expected_sha256": proof.hexdigest(),
              "checked_movement_deliveries": len(peers) * len(moves)}
    if args.rate:
        result["scheduled_send_lateness_ms"] = percentiles(delays)
    return result


def counts(child):
    child.stdin.write("counts\n")
    child.stdin.flush()
    return json.loads(child.stdout.readline())


def run(args):
    use_tree(args.assets, args.assets)
    systems = template_systems(args.assets)
    templates = {kind: list(systems[kind]) for kind in KINDS}
    modes = [(tree, workers) for tree in args.server for workers in args.workers]
    records, expected = [], {}
    with TemporaryDirectory(prefix="of-native-inventory-") as folder:
        root = Path(folder)
        seed = root / "seed"
        seed.mkdir()
        with realm(args.server[0], args.assets, seed, args.clients, 0) as (peers, _):
            pids = [p.pid for p in peers]
        with closing(sqlite3.connect(seed / "game.sqlite")) as conn, conn:
            seed_items(conn, pids, templates, args.items_per_kind, args.seed)
        for round_no in range(args.rounds):
            # Every mode visits a different position in successive rounds.
            offset = round_no % len(modes)
            for tree, workers in modes[offset:] + modes[:offset]:
                with TemporaryDirectory(dir=root) as copy:
                    state = Path(copy)
                    shutil.copytree(seed, state, dirs_exist_ok=True)
                    with realm(tree, args.assets, state, args.clients, workers, args.diagnostics) as (peers, child):
                        assert [p.pid for p in peers] == pids
                        with closing(sqlite3.connect(state / "game.sqlite", isolation_level=None)) as conn:
                            inventories = [Inventory(conn, pid, systems) for pid in pids]
                            preflight = verify_before_timing(peers, inventories, conn, systems)
                            stages = {}
                            if args.diagnostics:
                                counts(child)
                            for width in args.widths:
                                for scenario in args.scenarios:
                                    key = f"{scenario}{width}"
                                    result = phase(peers, inventories, conn, width, scenario, len(stages), args)
                                    if args.diagnostics:
                                        result["worker_route"] = counts(child)
                                    stages[key] = result
                            checks = {"preflight": preflight["expected_sha256"],
                                      **{key: value["expected_sha256"] for key, value in stages.items()}}
                            if expected and checks != expected:
                                raise AssertionError("Responses differ across modes or rounds")
                            expected = checks
                            records.append({"round": round_no + 1, "server": str(tree), "workers": workers,
                                            "preflight": preflight, "stages": stages})
                            print(f"Round {round_no + 1}, {tree.name}, {workers} workers: " +
                                  ", ".join(f"{k} {v['ops_s']:.0f} ops/s" for k, v in stages.items()), file=sys.stderr)
    summary = []
    for tree, workers in modes:
        subset = [r["stages"] for r in records if r["workers"] == workers and r["server"] == str(tree)]
        stats = {}
        for key in subset[0]:
            samples = [entry[key] for entry in subset]
            stats[key] = {"ops_s": median(s["ops_s"] for s in samples),
                          "rtt_ms": {kind: {q: median(s["rtt_ms"][kind][q] for s in samples) for q in ("p95", "p99")}
                                     for kind in samples[0]["rtt_ms"]}}
        summary.append({"server": str(tree), "workers": workers, "stages": stats})
    host = {"platform": platform.platform(), "cpu": platform.processor(), "logical_cpus": os.cpu_count(),
            "python": sys.version, "sqlite": sqlite3.sqlite_version}
    hashes = {str(tree): {p: hashlib.sha256((tree / p).read_bytes()).hexdigest()
                          for p in ("app/local_game_service.py", "app/inventory_read_workers.py",
                                    "app/upstream/utils/inventory_index.py") if (tree / p).exists()} for tree in args.server}
    return {"host": host, "parameters": vars(args), "server_sha256": hashes, "runs": records, "medians": summary}


def main():
    if sys.argv[1:2] == ["_serve"]:
        tree, assets, state = map(Path, sys.argv[2:5])
        serve(tree, assets, state, int(sys.argv[5]), bool(int(sys.argv[6])))
        return
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", action="append", type=Path, help="repeat to compare unpacked server trees")
    parser.add_argument("--assets", type=Path, default=DEFAULT_SERVER, help="fixed client helpers, vendor and hydrated resources")
    parser.add_argument("--workers", type=int, nargs="+", choices=(0, 2, 4), default=[0])
    parser.add_argument("--widths", type=int, nargs="+", default=[20, 256])
    parser.add_argument("--short-page-percent", type=int, default=0,
                        help="replace this percentage of each larger page workload with 20-record pages")
    parser.add_argument("--scenarios", nargs="+", choices=("pure", "mixed"), default=["pure", "mixed"])
    parser.add_argument("--clients", type=int, default=8, help="multiple of four, in one plaza")
    parser.add_argument("--items-per-kind", type=int, default=256)
    parser.add_argument("--seed", type=int, default=0, help="deterministic item templates and page offsets")
    parser.add_argument("--steps", type=int, default=32, help="operations per client per phase, multiple of four")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--rate", type=float, default=0, help="aggregate scheduled ops/s, zero runs closed-loop at saturation")
    parser.add_argument("--seconds", type=float, help="with --rate derive steps for each phase, rounded down to a multiple of four")
    parser.add_argument("--diagnostics", action="store_true", help="count published/fallback on the host, separately from performance runs")
    parser.add_argument("--output", type=Path, help="write JSON to a file, default is stdout")
    args = parser.parse_args()
    args.server = [p.resolve() for p in (args.server or [DEFAULT_SERVER])]
    args.assets = args.assets.resolve()
    if args.clients < 4 or args.clients > 16 or args.clients % 4:
        parser.error("--clients must be 4, 8, 12 or 16")
    if not 1 <= args.items_per_kind <= 2500 or any(w < 1 or w > args.items_per_kind for w in args.widths):
        parser.error("widths must be positive and fit --items-per-kind (1..2500)")
    if not 0 <= args.short_page_percent <= 100 or (args.short_page_percent and min(args.widths) < 20):
        parser.error("short-page percent must be 0..100 and the selected widths must be at least 20")
    if args.seconds is not None:
        if args.rate <= 0 or args.seconds <= 0:
            parser.error("--seconds needs a positive --rate and duration")
        args.steps = int(args.rate * args.seconds / args.clients / 4) * 4
    if not 4 <= args.steps <= 1_000_000 or args.steps % 4 or args.rounds < 1 or args.rate < 0:
        parser.error("require positive rounds, nonnegative rate and 4..1000000 steps divisible by four")
    if any(len(values) != len(set(values)) for values in (args.server, args.workers, args.widths, args.scenarios)):
        parser.error("duplicate server, worker count, page width or scenario")
    result = json.dumps(run(args), ensure_ascii=False, indent=2, default=str)
    if args.output:
        args.output.write_text(result + "\n", encoding="utf-8")
    else:
        print(result)


if __name__ == "__main__":
    main()
