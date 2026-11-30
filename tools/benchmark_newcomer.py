"""Measure due newcomer heartbeat work and compare notice and save digests between server trees."""
import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace


def run(server, resources, pulls, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / path) for path in ("app", "app/upstream", "vendor/common", "vendor/" + platform)]
    from local_identity import LocalIdentity
    from private_gacha import setup as setup_gacha
    import private_newcomer as newcomer
    from private_shop import CN
    from proto import net_pb2 as pb
    from realm_database import open_game_database
    from utils import db, res_loader

    res_loader.init(resources)
    instant = datetime(2026, 11, 28, 10, tzinfo=CN)
    rules = res_loader.res.index("Achieve", "achieve")
    digest = hashlib.sha256()
    results = {}
    with TemporaryDirectory(prefix="of-newcomer-") as temp:
        root = Path(temp)
        open_game_database(LocalIdentity(root / "identity.sqlite3"), root)
        try:
            setup_gacha()
            for player, name, history in ((1, "partial", pulls), (2, "complete", pulls), (3, "short", 17)):
                db.conn.execute("INSERT INTO players(player_id,player_name) VALUES(?,?)", (player, name))
                db.set_players_info(player, "team", [101001, 101002, 101002])
                for char in range(101001, 101025):
                    actor = pb.Character(character_id=char, level=30, star=3)
                    db.conn.execute("INSERT INTO characters VALUES(?,?,?)", (player, char, actor.SerializeToString()))
                db.conn.executemany("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(?,1,1,0)",
                                    ((player,) for _ in range(history)))
                db.conn.execute("INSERT INTO player_kv VALUES(?,'life_book',?,?)", (player, "3:17", 2))
                quest = pb.Quest(quest_id=101097, status=pb.QuestStatus_Finish)
                db.set_quest(player, quest.quest_id, quest.SerializeToString())
                if name == "complete":
                    for task in newcomer.tasks():
                        key = task["achieve_i_d"]
                        # Imported counts above their display ceiling must survive a read.
                        saved = pb.Achieve(achieve_id=key, count=rules[key]["count_param"] + 1)
                        db.set_achieve(player, key, saved.SerializeToString())
                db.conn.commit()

                def send(msg_id, message, packet):
                    payload = message.SerializeToString(deterministic=True)
                    digest.update(msg_id.to_bytes(4, "big") + len(payload).to_bytes(4, "big") + payload)

                session = SimpleNamespace(player_id=player, active_event_ids={newcomer.NEWCOMER}, send=send)

                def tick():
                    session.newcomer_checked = float("-inf")
                    newcomer.heartbeat(session, instant)

                tick()
                assert session.newcomer_counts[80100203] == (30 if name == "complete" else min(30, history))
                assert session.newcomer_counts[80100604] == (100 if name == "complete" else min(100, history))
                newcomer.record(session, 134)
                tick()
                # Count SQL separately to keep SQLite tracing out of the timing samples.
                statements = []
                db.conn.set_trace_callback(statements.append)
                tick()
                db.conn.set_trace_callback(None)
                samples = []
                for _ in range(rounds):
                    start = perf_counter_ns()
                    tick()
                    samples.append(perf_counter_ns() - start)
                results[name] = {"tick_p50_us": round(median(samples) / 1000, 2), "queries": len(statements)}
                digest.update(json.dumps(list(session.newcomer_counts.items())).encode())
                for key, blob in db.conn.execute("SELECT achieve_id,achieve_blob FROM achieve "
                                                 "WHERE player_id=? ORDER BY achieve_id", (player,)):
                    digest.update(key.to_bytes(4, "big") + len(blob).to_bytes(4, "big") + blob)
        finally:
            db.exit()
    return dict(pulls=pulls, rounds=rounds, cases=results, sha256=digest.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--resources", type=Path)
    parser.add_argument("--pulls", type=int, default=20000)
    parser.add_argument("--rounds", type=int, default=200)
    args = parser.parse_args()
    if args.pulls < 0 or args.rounds < 1:
        parser.error("--pulls must be nonnegative and --rounds must be positive")
    print(json.dumps(run(args.server.resolve(), args.resources or args.server / "resources", args.pulls, args.rounds)))
