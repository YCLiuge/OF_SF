"""Measure native chest pickup and temporary bag sort on a disposable realm."""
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
from time import perf_counter_ns, process_time_ns


def cpu_counter():
    if sys.platform != "win32":
        return process_time_ns, "process_cpu_ms"
    # Windows process CPU time can advance in ticks larger than a handler call.
    import ctypes
    def cycles():
        result = ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.QueryProcessCycleTime(ctypes.c_void_p(-1), ctypes.byref(result)):
            raise ctypes.WinError()
        return result.value
    return cycles, "process_cpu_million_cycles"


def measure(server, assets, players, slots, rounds):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / p) for p in ("app", "app/upstream", "tests")] + [
        str(assets / "vendor" / p) for p in ("common", platform)]
    from local_game_service import LocalGameService, MsgId, pb
    from local_game_wire import encode, receive
    from local_identity import LocalIdentity
    from private_inventory import compact, replace_slots
    from test_game_realm import join, login
    from test_native_gacha import call
    from utils import db
    from utils.pb_create import make_item
    from utils.res_loader import res
    cpu_now, cpu_label = cpu_counter()

    def request(sock, message, body, seq, proof):
        reply_id = getattr(MsgId, message + "Rsp")
        sock.sendall(encode(getattr(MsgId, message + "Req"), body.SerializeToString(), seq))
        notices = []
        while True:
            head, raw = receive(sock)
            if head.msg_id == MsgId.PackNotice:
                notices.append(pb.PackNotice.FromString(raw))
            if head.msg_id == reply_id and head.packet_id == seq:
                reply = getattr(pb, message + "Rsp").FromString(raw)
                assert reply.status == pb.StatusCode_OK
                if message == "TreasureBoxPickup":
                    assert len(reply.items) == 1 and len(notices) == 1
                    assert len(notices[0].items) == slots and notices[0].is_clear_temp_pack
                else:
                    assert len(reply.temp_pack.item_infos) == slots and not notices
                for value in (*notices, reply):
                    proof.update(value.SerializeToString(deterministic=True))
                return

    with TemporaryDirectory(prefix="of-bag-") as temp, ExitStack() as stack:
        root = Path(temp)
        identity = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(identity, root, assets / "resources", port=0)
        host.start()
        stack.callback(host.stop)
        templates = sorted(key for key, row in res.index("Item", "item").items()
                           if row.get("new_bag_item_tag") == 8 and row.get("stack_count") == 10)[:slots]
        clients, player_ids = [], []
        for number in range(players):
            profile = identity.create_profile(f"bag{number}")
            sock, _, pid = login(host.port, identity.issue_ticket(*profile))
            stack.enter_context(sock)
            join(sock)
            assert call(sock, "ChangeSceneChannel", 60, scene_id=100, channel_label=1).status == pb.StatusCode_OK
            call(sock, "PlayerPing", 61)
            with host.lock, db.conn:
                held = compact([make_item(t, 1, pid) for t in templates])
                for item in held.values():
                    item.pack_type = pb.ItemDetail.PackType_TempPack
                replace_slots(pid, held)
                for i in range(rounds + 1):
                    box = pb.TreasureBoxData(index=100+i, box_id=3001, state=pb.TreasureBoxState_Open)
                    value = box.rewards.add()
                    value.CopyFrom(make_item(templates[i % slots], 1, pid))
                    value.pack_type = pb.ItemDetail.PackType_TempStorageArea
                    db.conn.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template,data) "
                                    "VALUES(?,100,1,?,3001,?)", (pid, 100+i, box.SerializeToString()))
            clients.append(sock)
            player_ids.append(pid)

        def pickup(i):
            return pb.TreasureBoxPickupReq(box_type=1, box_index=100+i, pick_index=-1)

        # Count only bag writes during a separate untimed sample. The timed
        # workload executes with tracing off on both server versions.
        writes = {}
        traced = []
        for message, body in (("TreasureBoxPickup", pickup(0)), ("TempPackSort", pb.TempPackSortReq())):
            with host.lock:
                db.conn.set_trace_callback(traced.append)
            try:
                request(clients[0], message, body, 80, sha256())
            finally:
                with host.lock:
                    db.conn.set_trace_callback(None)
            writes[message] = sum("private_temp_pack" in sql.lower() and sql.lstrip().upper().startswith(
                ("DELETE", "INSERT", "UPDATE", "REPLACE")) for sql in traced)
            traced.clear()
        for sock in clients[1:]:
            request(sock, "TreasureBoxPickup", pickup(0), 80, sha256())

        gate = Barrier(players + 1)
        def worker(sock):
            proof = sha256()
            timings = {"pickup": [], "sort": []}
            gate.wait()
            for i in range(1, rounds + 1):
                for key, name, body in (("pickup", "TreasureBoxPickup", pickup(i)),
                                        ("sort", "TempPackSort", pb.TempPackSortReq())):
                    start = perf_counter_ns()
                    request(sock, name, body, 100 + i, proof)
                    timings[key].append(perf_counter_ns() - start)
            return proof.digest(), timings

        proof = sha256()
        samples = {"pickup": [], "sort": []}
        with ThreadPoolExecutor(players) as pool:
            pending = [pool.submit(worker, sock) for sock in clients]
            cpu = cpu_now()
            begin = perf_counter_ns()
            gate.wait()
            for future in pending:
                digest, times = future.result()
                proof.update(digest)
                for tag in samples:
                    samples[tag].extend(times[tag])
            wall, cpu = perf_counter_ns() - begin, cpu_now() - cpu
        with host.lock:
            for pid in player_ids:
                saved = db.conn.execute("SELECT detail FROM private_temp_pack WHERE player_id=? ORDER BY slot", (pid,))
                for i, (blob,) in enumerate(saved):
                    entry = pb.ItemDetail.FromString(blob).main_item
                    assert entry.item_id == templates[i]
                    assert entry.base_item.num == 1 + len(range(i, rounds + 1, slots))
                    proof.update(blob)
                assert db.conn.execute("SELECT count(*) FROM private_boxes WHERE player_id=? AND claimed=1",
                                       (pid,)).fetchone() == (rounds + 1,)
    results = {"players": players, "slots": slots, "per_player_rounds": rounds, "bag_writes": writes,
               cpu_label: round(cpu/1e6, 3), "wall_ms": round(wall/1e6, 3), "sha256": proof.hexdigest()}
    for key, values in samples.items():
        values.sort()
        results[key + "_ms"] = {f"p{p}": round(values[ceil(len(values)*p/100)-1]/1e6, 4) for p in (50, 95)}
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1]/"OverField-Server")
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--players", type=int, default=4)
    parser.add_argument("--slots", type=int, default=30)
    parser.add_argument("--rounds", type=int, default=90)
    args = parser.parse_args()
    if not (1 <= args.players <= 24 and 1 <= args.slots <= 30 and 1 <= args.rounds < args.slots * 9):
        parser.error("Use 1–24 players, 1–30 slots and fewer than 9 rounds per slot")
    print(json.dumps(measure(args.server.resolve(), (args.assets or args.server).resolve(),
                             args.players, args.slots, args.rounds)))
