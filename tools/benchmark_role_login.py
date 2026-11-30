"""Compare first and returning native TCP logins using one temporary on-disk realm per revision.

Run with the same --players and --assets, changing --server between revisions.
The hashes cover the main login reply and persisted achievement and starter item records.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch


def run(server, assets, players):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / path) for path in ("app", "app/upstream", "tests")]
    sys.path[:0] = [str(assets / "vendor" / path) for path in ("common", platform)]
    from local_game_service import LocalGameService
    from local_identity import LocalIdentity
    from test_game_realm import login, join
    from utils import db

    def digest_records(rows):
        digest = sha256()
        for *keys, blob in rows:
            for key in keys:
                digest.update(key.to_bytes(8, "big"))
            digest.update(len(blob).to_bytes(4, "big"))
            digest.update(blob)
        return digest.hexdigest()

    report = {}
    with TemporaryDirectory(prefix="of-role-login-") as tmp, patch("time.time", new=lambda: 1795485600.0):
        root = Path(tmp)
        owner = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(owner, root, assets / "resources", port=0)
        host.start()
        try:
            def enter(index, profile):
                random.seed(index)  # Identical starting gear rolls across revisions.
                ticket = owner.issue_ticket(*profile)
                start = perf_counter_ns()
                sock, _, _ = login(host.port, ticket)
                admitted = perf_counter_ns()
                with sock:
                    main, _ = join(sock)
                    joined = perf_counter_ns()
                with host.slot_available:
                    if not host.slot_available.wait_for(lambda: profile[0] not in host.active, 5):
                        raise RuntimeError("Timed out waiting for role disconnect")
                return (admitted - start)/1e6, (joined - start)/1e6, main.SerializeToString(deterministic=True)

            cold_gate, cold_scene, _ = enter(0, owner.create_profile("Warmup"))
            report["cold_first_ms"] = {"admission": round(cold_gate, 3), "through_scene": round(cold_scene, 3)}
            profiles = [owner.create_profile("Bench" + str(i)) for i in range(players)]
            for phase in ("first", "return"):
                results = [enter(i+1, profile) for i, profile in enumerate(profiles)]
                report[phase] = {"admission_ms": round(median(r[0] for r in results), 3),
                                 "through_scene_ms": round(median(r[1] for r in results), 3),
                                 "main_sha256": digest_records((i, raw) for i, (_, _, raw) in enumerate(results))}
            inserts = 0
            def count(sql):
                nonlocal inserts
                if sql.upper().startswith("INSERT OR REPLACE INTO ACHIEVE"):
                    inserts += 1
            db.conn.set_trace_callback(count)
            try:
                enter(players + 1, owner.create_profile("Trace"))
            finally:
                db.conn.set_trace_callback(None)
            report["achievement_insert_statements"] = inserts
            with host.lock:
                for table, key, blob in (("achieve", "achieve_id", "achieve_blob"),
                                         ("items", "item_id", "item_detail_blob"),
                                         ("items_s", "instance_id", "item_detail_blob")):
                    report[table + "_sha256"] = digest_records(db.conn.execute(
                        f"SELECT rowid,player_id,{key},{blob} FROM {table} ORDER BY rowid"))
        finally:
            host.stop()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path, help="Extracted server containing resources and vendor")
    parser.add_argument("--players", type=int, default=8)
    args = parser.parse_args()
    if args.players < 1:
        parser.error("--players must be positive")
    print(json.dumps(run(args.server.resolve(), (args.assets or args.server).resolve(), args.players), indent=2))
