"""Exercise concurrent native ten-pulls against a disposable realm with existing history.

Compare two server trees using the same archived dependencies and --assets. Each request is
replayed once. The digest covers full replies, inventory notifications, balances, pity and
the supplementary grant attached to every new draw. Draw outcomes are fixed for comparison.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns
from unittest.mock import patch


def run(server, assets, players, history, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / name) for name in ("app", "app/upstream", "tests")]
    sys.path[:0] = [str(assets / "vendor" / name) for name in ("common", platform)]
    from local_game_service import LocalGameService, pb
    from local_identity import LocalIdentity
    from realm_gacha import configure, defaults
    from test_game_realm import login, join
    from test_native_gacha import call
    from test_native_gacha_atomicity import draw, balance, set_balance
    from utils import db

    start = Barrier(players, timeout=40)
    samples = []
    proof = sha256()
    with TemporaryDirectory(prefix="of-recruit-draw-") as folder:
        state = Path(folder) / "realm"
        state.mkdir()
        owner = LocalIdentity(state / "identity.sqlite3")
        settings = defaults()
        next(pool for pool in settings["pools"] if pool["id"] == 2000)["sr_pity"] = 0
        configure(state, settings)
        host = LocalGameService(owner, state, assets / "resources", port=0)
        host.start()
        try:
            with ExitStack() as stack:
                peers = []
                insert_ns = 0
                for index in range(players):
                    profile = owner.create_profile(f"draw{index}")
                    sock, _, pid = login(host.port, owner.issue_ticket(*profile))
                    stack.enter_context(sock)
                    join(sock)
                    call(sock, "PlayerPing", 10)
                    with host.lock, db.conn:
                        set_balance(pid, 104, rounds * 10 + 1)
                        begin = perf_counter_ns()
                        db.conn.executemany("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) "
                                            "VALUES(?,2000,10040,?)", ((pid, n) for n in range(history)))
                        insert_ns += perf_counter_ns() - begin
                    peers.append((sock, pid))
                stack.enter_context(patch("private_gacha.outcome", new=lambda *args: (10040, 0)))

                def worker(peer):
                    sock, _ = peer
                    digest = sha256()
                    durations = []
                    start.wait()
                    for n in range(rounds):
                        begin = perf_counter_ns()
                        rsp, pack = draw(sock, 100 + n)
                        durations.append(perf_counter_ns() - begin)
                        assert rsp.status == pb.StatusCode_OK and len(rsp.items) == 10
                        assert rsp.info.gacha_times == history + 1 + (n + 1) * 10 and len(pack) == 1
                        replay, notices = draw(sock, 100 + n)
                        assert replay == rsp and not notices
                        for message in (rsp, *pack):
                            digest.update(message.SerializeToString(deterministic=True))
                    return digest.digest(), durations

                first_draws = []
                for sock, _ in peers:
                    begin = perf_counter_ns()
                    warm, _ = draw(sock, 90, single=True)
                    first_draws.append(perf_counter_ns() - begin)
                    assert warm.status == pb.StatusCode_OK
                with ThreadPoolExecutor(max_workers=players) as pool:
                    for digest, durations in pool.map(worker, peers):
                        proof.update(digest)
                        samples.extend(durations)
                with host.lock:
                    for _, pid in peers:
                        assert balance(pid, 104) == 0
                        assert db.get_total_gacha_num(pid, 2000) == history + 1 + rounds * 10
                        assert db.get_gacha_guarantee(pid, 2000) == 0
                        selected = db.conn.execute("""SELECT g.item_id,r.origin,r.is_new,r.extras FROM gacha_record g
                            JOIN private_gacha_rewards r ON g.id=r.record_id WHERE g.player_id=? ORDER BY g.id""", (pid,))
                        grants = list(selected)
                        assert len(grants) == 1 + rounds * 10
                        proof.update(json.dumps([grants,balance(pid,107),balance(pid,111)]).encode())
        finally:
            host.stop()
    samples.sort()
    return {"players": players, "prior_draws_per_player": history, "ten_pulls": len(samples),
            "first_single_p50_ms": round(sorted(first_draws)[math.ceil(players * .5)-1] / 1e6, 4),
            "p50_ms": round(samples[math.ceil(len(samples) * .5)-1] / 1e6, 4),
            "p95_ms": round(samples[math.ceil(len(samples) * .95)-1] / 1e6, 4),
            "history_insert_us_per_row": round(insert_ns / (players * history) / 1000, 3) if history else None,
            "sha256": proof.hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--history", type=int, default=50000)
    parser.add_argument("--rounds", type=int, default=24)
    args = parser.parse_args()
    if not 1 <= args.players <= 24 or args.history < 0 or args.rounds < 1:
        parser.error("Select 1–24 players, nonnegative history and positive rounds")
    print(json.dumps(run(args.server.resolve(), (args.assets or args.server).resolve(),
                         args.players, args.history, args.rounds)))
