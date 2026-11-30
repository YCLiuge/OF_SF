"""Compare battle-pass heartbeat and notice work on an isolated in-memory realm database.

Run this script twice with the same Python, --assets and --iterations, changing --server
to each revision's OverField-Server directory. The reply, token and history digests should match.
"""
import argparse
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from types import SimpleNamespace


INSERT = "INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(?,?,?,?)"


def milliseconds(operation, iterations):
    samples = []
    for _ in range(5):
        start = perf_counter_ns()
        for _ in range(iterations):
            operation()
        samples.append((perf_counter_ns() - start) / iterations / 1e6)
    return round(median(samples), 5)


def run(server, assets, iterations):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / "app"), str(server / "app/upstream"),
                    str(assets / "vendor/common"), str(assets / "vendor" / platform)]
    from config import Config
    from local_game_service import open_game_database, pb
    from local_identity import LocalIdentity
    import private_battle_pass as battle_pass
    import private_gacha
    from utils import db
    from utils.res_loader import res

    res.load(assets / "resources")
    activity = res.index("Activity", "activity")[260815070]
    template = battle_pass._template(activity)
    instant = datetime(2026, 11, 24, 3, 55, tzinfo=battle_pass.shop.CN)
    opening = int(datetime.fromisoformat(activity["opening_time"]).replace(tzinfo=battle_pass.shop.CN).timestamp())
    end = int(instant.timestamp())
    def notice(player):
        message = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
        battle_pass._pass_info(SimpleNamespace(player_id=player), message, activity, template, instant)
        return message

    Config.IN_MEMORY = True
    with TemporaryDirectory(prefix="of-pass-") as tmp:
        state = Path(tmp)
        open_game_database(LocalIdentity(state / "identity.sqlite3"), state)
        with closing(db.conn) as conn:
            with conn:
                conn.executemany("INSERT INTO players(player_id) VALUES(?)", [(i,) for i in (*range(1, 9), 500)])
                # The pre-existing draw-history index is already present on an old save.
                conn.execute("CREATE INDEX IF NOT EXISTS private_gacha_history ON gacha_record(player_id,gacha_id,id)")
                conn.executemany(INSERT, ((1 + n % 8, n % 101, n, opening - 500 + n % 100) for n in range(160000)))
                conn.executemany(INSERT, ((4, n % 113, n, opening + n % 10) for n in range(50000)))
                conn.executemany(INSERT, [(4, 2000, 1, end), (4, 2000, 2, end + 1),
                                          (2, 2000, 3, opening - 1), (2, 2000, 4, opening),
                                          (2, 2000, 5, end), (2, 2000, 6, end + 1)])
                # Equal-second tutorial draws spanning three pages; all precede the season.
                conn.executemany(INSERT, ((4, 2000, 100+i, opening-1) for i in range(13)))
                private_gacha.setup()
            report = {"rows": conn.execute("SELECT count(*) FROM gacha_record").fetchone()[0],
                      "main_mib": conn.execute("PRAGMA page_count").fetchone()[0] *
                                  conn.execute("PRAGMA page_size").fetchone()[0] / 2**20}
            for label, player, expected in (("large", 4, 50001), ("two_in_season", 2, 2), ("empty", 500, 0)):
                def token():
                    return battle_pass._progress_token(player, [activity], instant)

                reply = notice(player)
                progress = {g.achieve_id: g.count for g in reply.quest_info_lst}
                assert [progress[80200500+i] for i in range(3)] == [min(expected, cap) for cap in (10, 20, 30)]
                report[label] = {"heartbeat_ms": milliseconds(token, iterations),
                                 "notice_ms": milliseconds(lambda: notice(player), iterations),
                                 "reply_sha256": sha256(reply.SerializeToString(deterministic=True)).hexdigest(),
                                 "token_sha256": sha256(repr(token()).encode()).hexdigest()}
            history = [item for page in (1, 2, 3) for item in db.get_gacha_records(4, 2000, page)]
            assert [key for key, stamp in history] == [2, 1, *range(100, 113)]
            report["history_sha256"] = sha256(repr(history).encode()).hexdigest()
            writes = []
            for run_number in range(7):
                batch = [(1 + n % 8, n % 100, 123, end + run_number) for n in range(5000)]
                start = perf_counter_ns()
                with conn:
                    conn.executemany(INSERT, batch)
                writes.append((perf_counter_ns() - start) / len(batch) / 1000)
            report["insert_us_per_row"] = round(median(writes), 3)
            return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path, help="Server directory containing resources and vendor (defaults to --server)")
    parser.add_argument("--iterations", type=int, default=20)
    args = parser.parse_args()
    if args.iterations < 1:
        parser.error("--iterations must be positive")
    print(json.dumps(run(args.server.resolve(), (args.assets or args.server).resolve(), args.iterations), indent=2))
