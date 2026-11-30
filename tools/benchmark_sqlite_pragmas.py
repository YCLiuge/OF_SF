"""Compare 2000 KiB and 32 MiB main caches with default or memory temp store on one copied realm.

Windows private bytes and working set are sampled in the server process. Native TCP clients
run separately. File-system caches are warm; no machine-wide caches or live settings are changed.
"""
import argparse
from contextlib import closing, ExitStack
import hashlib
import json
from math import ceil
from pathlib import Path
import random
import shutil
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def seed_state(server, state, players, gear):
    from benchmark_resident_memory import player_clients, running
    from proto import net_pb2 as pb
    from utils import inventory_index
    with running(server, state, players) as (port, ask):
        profiles = ask("profiles")
        with ExitStack() as stack:
            _, pids, _, _ = player_clients(stack, port, ask("tickets", profiles), True)
    with closing(sqlite3.connect(state / "game.sqlite")) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for pid in pids:
            templates = []
            for raw, in conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id", (pid,)):
                item = pb.ItemDetail.FromString(raw)
                if item.main_item.HasField("weapon"):
                    weapon = item.main_item.weapon
                    weapon.ClearField("wearer_id")
                    if not weapon.random_property:
                        for kind in (1, 2, 3):
                            weapon.random_property.add(property_type=kind, value=120)
                    templates.append(item)
                    if len(templates) == 32:
                        break
            assert templates
            first_id = conn.execute("SELECT max(instance_id)+1 FROM items_s WHERE player_id=?", (pid,)).fetchone()[0]
            def records():
                for i in range(gear):
                    item = templates[i % len(templates)]
                    instance = first_id + i
                    item.main_item.weapon.instance_id = instance
                    yield pid, instance, item.SerializeToString()
            conn.executemany("INSERT INTO items_s VALUES(?,?,?)", records())
            conn.execute("UPDATE instance SET instance_id=max(instance_id,?) WHERE player_id=?", (first_id + gear - 1, pid))
            # Use an already-indexed old role in every copy. A one-off migration is a separate workload.
            inventory_index.page(conn, pid, "weapon", None, 0, 1)
    return profiles


def measure(server, seed, profiles, mode, pages, root):
    from benchmark_resident_memory import running
    from test_game_realm import login, join
    from test_observed_initialization import call
    login_times, page_times = [], []
    main_digest, page_digest = hashlib.sha256(), hashlib.sha256()
    with TemporaryDirectory(dir=root) as copied:
        state = Path(copied) / "state"
        shutil.copytree(seed, state)
        cache = 32768 if mode in ("cache32", "cache32_memory_temp") else 2000
        temp = mode in ("cache2000_memory_temp", "cache32_memory_temp")
        with running(server, state, len(profiles), cache_kib=cache, temp_memory=temp) as (port, ask):
            pragmas = ask("sqlite")
            assert pragmas["main.journal_mode"] == "wal" and pragmas["main.synchronous"] == 2
            assert pragmas["main.cache_size"] == -cache
            assert pragmas["temp_store"] == (2 if temp else 0)
            idle = ask("sample")
            peers = []
            rng = random.Random(489)
            with ExitStack() as stack:
                for ticket in ask("tickets", profiles):
                    start = perf_counter_ns()
                    sock, _, _ = login(port, ticket)
                    stack.enter_context(sock)
                    main, _ = join(sock)
                    login_times.append((perf_counter_ns() - start) / 1e6)
                    main_digest.update(main.SerializeToString(deterministic=True))
                    first = call(sock, "GetWeapon", start_index=0, end_index=1)
                    assert len(first.weapons) == 1
                    peers.append((sock, first.total_num))
                for _ in range(pages):
                    for sock, total in peers:
                        offset = rng.randrange(total - 19)
                        start = perf_counter_ns()
                        reply = call(sock, "GetWeapon", start_index=offset, end_index=offset + 20)
                        page_times.append((perf_counter_ns() - start) / 1e6)
                        assert reply.total_num == total and len(reply.weapons) == 20 and reply.end_index == offset + 20
                        page_digest.update(reply.SerializeToString(deterministic=True))
                final = ask("sample")
    return dict(mode=mode, pragmas=pragmas, login_p50_ms=round(median(login_times), 3),
                pages_p50_ms=round(median(page_times), 3),
                pages_p95_ms=round(sorted(page_times)[ceil(.95*len(page_times))-1], 3),
                startup_private_mib=round(idle[1]/2**20, 2), online_private_mib=round(final[1]/2**20, 2),
                online_working_set_mib=round(final[0]/2**20, 2),
                main_sha256=main_digest.hexdigest(), pages_sha256=page_digest.hexdigest())


def run(server, players, gear, pages, rounds):
    from benchmark_resident_memory import source_fingerprint, use
    with TemporaryDirectory(prefix="of-cache-") as tmp:
        root = Path(tmp)
        frozen = root / "code"
        for name in ("app", "tests", "resources", "vendor"):
            shutil.copytree(server / name, frozen / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        use(frozen)
        # Windows holds imported extension DLLs open until interpreter exit. The
        # controller loads the installed dependencies so its frozen copy can be removed.
        sys.path[:0] = [str(frozen / "tests"), str(server/"vendor/common"), str(server/"vendor/win64")]
        seed = root / "seed"
        profiles = seed_state(frozen, seed, players, gear)
        size = (seed / "game.sqlite").stat().st_size / 2**20
        print(json.dumps(dict(sqlite=sqlite3.sqlite_version, database_mib=round(size, 2),
                              app_sha256=source_fingerprint(frozen), players=players, added_weapons_per_player=gear,
                              pages_per_role=pages, rounds=rounds)), flush=True)
        modes = ("cache2000", "cache32", "cache2000_memory_temp", "cache32_memory_temp")
        digests = set()
        for trial in range(rounds):
            for index in range(4):
                row = measure(frozen, seed, profiles, modes[(index+trial)%4], pages, root)
                digests.add((row["main_sha256"], row["pages_sha256"]))
                if len(digests) != 1:
                    raise AssertionError("The settings changed a native login or page reply")
                print(json.dumps(dict(trial=trial+1, **row)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--players", type=int, default=12)
    parser.add_argument("--gear", type=int, default=14000)
    parser.add_argument("--pages", type=int, default=24)
    parser.add_argument("--rounds", type=int, default=3)
    args = parser.parse_args()
    if sys.platform != "win32" or min(args.players, args.gear, args.pages, args.rounds) < 1:
        parser.error("Windows with positive players, gear, pages and rounds required")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    run(args.server.resolve(), args.players, args.gear, args.pages, args.rounds)
