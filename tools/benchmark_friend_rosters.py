"""Measure native TCP friend lists on one disposable realm per server revision."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns


def run(server, assets, clients, players, friends, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / leaf) for leaf in ("app", "app/upstream", "tests")]
    sys.path[:0] = [str(assets / "vendor" / leaf) for leaf in ("common", platform)]
    from local_game_service import LocalGameService, pb
    from local_identity import LocalIdentity
    from test_game_realm import login, join
    from test_observed_initialization import call
    from utils import db

    with TemporaryDirectory(prefix="of-friend-rosters-") as tmp, ExitStack() as stack:
        root = Path(tmp)
        identity = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(identity, root, assets / "resources", port=0)
        host.start()
        stack.callback(host.stop)
        peers, roles = [], []
        for i in range(clients):
            sock, _, pid = login(host.port, identity.issue_ticket(*identity.create_profile(f"Bench{i}")))
            stack.enter_context(sock)
            join(sock)
            peers.append(sock)
            roles.append(pid)
        roles.extend(range(8000000, 8000000 + players - clients))
        with host.lock, db.conn:
            db.conn.executemany("INSERT INTO players(player_id) VALUES(?)", [(pid,) for pid in roles[clients:]])
            db.conn.executemany("""UPDATE players SET player_name=?,sign=?,birthday='2000-02-29',hide_value=?,
                is_hide_birthday=?,create_time=1700000000,last_login_time=1700000100 WHERE player_id=?""",
                [(f"Role{i}", f"Sign{i}", i % 8, i % 2, pid) for i,pid in enumerate(roles)])
            db.conn.executemany("INSERT INTO player_kv VALUES(?,'player','phone_case',?)",
                                [(pid, str(8100+i)) for i,pid in enumerate(roles) if i%3])
            links = ((pid, roles[(i+j)%players], pb.FriendStatus_FRIEND, f"Peer{j}")
                     for i,pid in enumerate(roles) for j in range(1, friends+1))
            db.conn.executemany("INSERT INTO friend(player_id,friend_id,friend_status,alias) VALUES(?,?,?,?)", links)

        def request(sock):
            reply = call(sock, "Friend", type=pb.FriendListType_FRIEND)
            assert reply.status == pb.StatusCode_OK and len(reply.info) == friends
            return reply.SerializeToString(deterministic=True)

        expected = [request(sock) for sock in peers]
        sql = []
        db.conn.set_trace_callback(sql.append)
        try:
            assert request(peers[0]) == expected[0]
        finally:
            db.conn.set_trace_callback(None)
        gate = Barrier(clients)
        def measure(i):
            times = []
            gate.wait()
            for _ in range(rounds):
                start = perf_counter_ns()
                raw = request(peers[i])
                times.append((perf_counter_ns()-start)/1e6)
                assert raw == expected[i]
            return times
        with ThreadPoolExecutor(clients) as pool:
            start = perf_counter_ns()
            times = sorted(t for group in pool.map(measure, range(clients)) for t in group)
            elapsed = (perf_counter_ns()-start)/1e9
    return dict(roles=players, online=clients, friends=friends, replies=len(times),
                queries=sum(s.lstrip().upper().startswith("SELECT") for s in sql),
                replies_per_second=round(len(times)/elapsed, 1), p50_ms=round(median(times), 3),
                p95_ms=round(times[ceil(len(times)*.95)-1], 3), sha256=sha256(b"".join(expected)).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--players", type=int, default=1000)
    parser.add_argument("--friends", type=int, default=100)
    parser.add_argument("--rounds", type=int, default=25)
    args = parser.parse_args()
    if not (0 < args.clients <= args.players and 0 < args.friends < args.players and args.rounds > 0):
        parser.error("Positive clients, players, rounds and fewer friends than players required")
    print(json.dumps(run(args.server.resolve(), (args.assets or args.server).resolve(),
                         args.clients, args.players, args.friends, args.rounds)))
