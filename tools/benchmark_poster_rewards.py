"""Compare native poster gallery claims on disposable realms with configurable instance inventories."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

from benchmark_exploration_bag import cpu_counter


def measure(server, assets, players, instances, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / p) for p in ("app","app/upstream","tests")] + [
        str(assets / "vendor" / p) for p in ("common",platform)]
    from local_game_service import LocalGameService, MsgId, pb
    from local_game_wire import encode, receive
    from local_identity import LocalIdentity
    from private_dungeons import _table
    from test_game_realm import join, login
    from test_native_gacha import call
    from utils import db
    from utils.pb_create import make_item

    def claim(sock, packet, gallery, proof, duplicate=False):
        body = pb.PosterIllustrationRewardReq(poster_illustration_id=gallery).SerializeToString()
        sock.sendall(encode(MsgId.PosterIllustrationRewardReq, body, packet))
        notes = []
        while True:
            head, raw = receive(sock)
            if head.msg_id in (MsgId.PackNotice,MsgId.AchieveNotice):
                notes.append(head.msg_id)
                proof.update(head.msg_id.to_bytes(4,"big") + raw)
            elif head.msg_id == MsgId.PosterIllustrationRewardRsp:
                assert head.packet_id == packet
                response = pb.PosterIllustrationRewardRsp.FromString(raw)
                if duplicate:
                    assert response.status == pb.StatusCode_POSTER_ILLUSTRATION_REWARDED and not notes
                else:
                    assert response.status == pb.StatusCode_OK and response.poster_illustration.poster_illustration_id == gallery
                    assert notes.count(MsgId.PackNotice) == 1 and len(response.items) == 1
                proof.update(raw)
                return

    def inventory_digest(pid):
        proof = sha256()
        for blob, in db.conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id",(pid,)):
            proof.update(blob)
        return proof.digest()

    with TemporaryDirectory(prefix="of-poster-grant-") as folder, ExitStack() as stack:
        root = Path(folder)
        owner = LocalIdentity(root/"identity.sqlite3")
        host = LocalGameService(owner, root, assets/"resources", port=0)
        host.start()
        stack.callback(host.stop)
        stack.enter_context(patch("private_posters.time", SimpleNamespace(time=lambda: 1234567890)))
        visible = _table("Poster","poster_illustration")
        catalog = [(row["illustration_i_d"],row["item_i_d"]) for row in _table("Poster","poster").values()
                   if visible.get(row.get("illustration_i_d"),{}).get("is_show")][:rounds+1]
        assert len(catalog) == rounds+1
        clients, roles = [], []
        for index in range(players):
            profile = owner.create_profile(f"album{index}")
            sock, _, pid = login(host.port, owner.issue_ticket(*profile))
            stack.enter_context(sock)
            join(sock)
            call(sock,"PlayerPing",50)
            with host.lock, db.conn:
                for _, template in catalog:
                    item = make_item(template,1,pid)
                    db.set_item_detail(pid,item.SerializeToString(),instance_id=item.main_item.poster.instance_id)
                # Valid native weapon/poster instances, plus ownership recorded through the normal grant above.
                filler = [(kind, make_item(template,1,pid)) for kind,template in (("weapon",1101104),("poster",10010))]
                first_id, = db.conn.execute("SELECT coalesce(max(instance_id),0)+1 FROM items_s WHERE player_id=?",
                                            (pid,)).fetchone()
                def rows():
                    for i in range(instances):
                        kind, detail = filler[i%2]
                        iid = first_id+i
                        getattr(detail.main_item,kind).instance_id = iid
                        yield pid, iid, detail.SerializeToString()
                db.conn.executemany("INSERT INTO items_s VALUES(?,?,?)", rows())
                roles.append((pid,inventory_digest(pid)))
            clients.append(sock)
        scans = []
        getter = db.get_item_detail
        def count_reads(*args, **kwargs):
            rows = getter(*args, **kwargs)
            if kwargs.get("table") == "items_s":
                scans.append(len(rows))
            return rows
        with patch.object(db, "get_item_detail", count_reads):
            claim(clients[0],60,catalog[0][0],sha256())
        for sock in clients[1:]:
            claim(sock,60,catalog[0][0],sha256())

        cpu_now, cpu_label = cpu_counter()
        starts = []
        gate = Barrier(players+1, action=lambda: starts.extend((perf_counter_ns(),cpu_now())))
        def worker(sock):
            gate.wait()
            proof, timings = sha256(), []
            for index, (gallery, _) in enumerate(catalog[1:], 100):
                before = perf_counter_ns()
                claim(sock,index,gallery,proof)
                timings.append(perf_counter_ns()-before)
                claim(sock,index,gallery,proof,duplicate=True)
            return timings, proof.digest()
        with ThreadPoolExecutor(players) as pool:
            pending = [pool.submit(worker,sock) for sock in clients]
            gate.wait()
            runs = [job.result() for job in pending]
            elapsed, cpu = perf_counter_ns()-starts[0], cpu_now()-starts[1]
        timings = sorted(t for run,_ in runs for t in run)
        proof = sha256()
        with host.lock:
            for (_,digest), (pid,before) in zip(runs,roles):
                proof.update(digest)
                assert before == inventory_digest(pid)
                claims = db.conn.execute("SELECT key,claim_time FROM claimed_rewards WHERE player_id=? "
                                         "AND system='poster_illustration' ORDER BY key",(pid,)).fetchall()
                assert len(claims)==len(catalog)
                proof.update(json.dumps(claims).encode())
                for currency in (102,111,112):
                    proof.update(db.get_item_detail(pid,currency) or b"")
    return {"players":players,"extra_instances":instances,"claims":len(timings),"replays":len(timings),
            "instance_rows_decoded_per_sample_claim":sum(scans),"ms":round(elapsed/1e6,2),
            cpu_label:round(cpu/1e6,2),"p50_ms":round(timings[ceil(len(timings)*.5)-1]/1e6,4),
            "p95_ms":round(timings[ceil(len(timings)*.95)-1]/1e6,4),"sha256":proof.hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1]/"OverField-Server")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--instances", type=int, default=4000)
    parser.add_argument("--rounds", type=int, default=32)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 111 or not 1 <= args.players <= 24 or args.instances < 0:
        parser.error("Use 1–111 claims per player, 1–24 players and a nonnegative inventory size")
    print(json.dumps(measure(args.server.resolve(),(args.assets or args.server).resolve(),args.players,args.instances,args.rounds)))
