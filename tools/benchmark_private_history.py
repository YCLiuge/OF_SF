"""Measure concurrent native private history reads and profile writes on a disposable realm."""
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


def measure(server, assets, readers, rounds, legacy):
    platform = "win64" if sys.platform == "win32" else "linux-x86_64"
    sys.path[:0] = [str(server / p) for p in ("app", "app/upstream", "tests")] + [
        str(assets / "vendor" / p) for p in ("common", platform)]
    from local_game_service import LocalGameService, MsgId, pb
    from local_game_wire import encode, receive
    from local_identity import LocalIdentity
    from private_chat import DM, global_value, unread
    import realm_uids
    from test_game_realm import join, login
    from utils import db

    with TemporaryDirectory(prefix="of-dm-history-") as temp:
        root = Path(temp)
        ident = LocalIdentity(root / "identity.sqlite3")
        host = LocalGameService(ident, root, assets / "resources", port=0)
        host.start()
        with ExitStack() as stack:
            stack.callback(host.stop)
            clients, players = [], []
            for i in range(2 * readers):
                profile = ident.create_profile(f"Chat{i}")
                sock, _, pid = login(host.port, ident.issue_ticket(*profile))
                clients.append(stack.enter_context(sock))
                players.append(pid)
                join(sock)
            requests, expected = [], []
            with host.lock, db.conn:
                if legacy:
                    db.conn.executemany("INSERT INTO realm_public_uids VALUES(?,?)",
                                        [(p, p + 100_000) for p in players])
                    realm_uids.refresh(db.conn)
                for i in range(readers):
                    player, peer = players[i], players[i + readers]
                    body = pb.PrivateChatMsgRecordReq(target_player_id=realm_uids.wire_uid(peer))
                    requests.append(body.SerializeToString())
                    messages = []
                    for seq in range(global_value("ChatMsgRecordLimit")):
                        sender = (player, peer)[seq % 2]
                        msg = pb.ChatMsgData(player_id=sender, text=f"message {i}/{seq}", send_time=seq+1)
                        result = db.conn.execute("INSERT INTO private_chat_messages(kind,room,subroom,author,sent,body)"
                                                 " VALUES(?,?,?,?,?,?)",
                                                 (DM, min(player, peer), max(player, peer), sender, seq+1, msg.SerializeToString()))
                        messages.append(msg)
                    unread(player, peer, result.lastrowid, False)
                    response = pb.PrivateChatMsgRecordRsp(status=pb.StatusCode_OK, msg_record=messages[::-1])
                    expected.append(realm_uids.outgoing(response).SerializeToString())

            def request(i, step):
                if i < readers:
                    tag = "PrivateChatMsgRecord"
                    body, reply = requests[i], expected[i]
                else:
                    tag = "ChangeSign"
                    value = f"Sig{i}step{step}"
                    body = pb.ChangeSignReq(sign=value).SerializeToString()
                    reply = pb.ChangeSignRsp(status=pb.StatusCode_OK, sign=value).SerializeToString()
                clients[i].sendall(encode(getattr(MsgId, tag + "Req"), body, step + 30))
                reply_id = getattr(MsgId, tag + "Rsp")
                while True:
                    head, raw = receive(clients[i])
                    if head.msg_id == reply_id and head.packet_id == step + 30:
                        if raw != reply:
                            raise ValueError(f"Unexpected {tag} response for client {i}")
                        return

            for i in range(readers):
                request(i, 0)
                request(i, 1)
            locked_us = []
            handler = host.handlers[MsgId.PrivateChatMsgRecordReq]
            original = handler.handle
            def timed(*args):
                start = perf_counter_ns()
                result = original(*args)
                locked_us.append((perf_counter_ns() - start) / 1000)
                return result
            gate = Barrier(len(clients) + 1)
            def worker(i):
                gate.wait()
                timings = []
                for step in range(rounds):
                    before = perf_counter_ns()
                    request(i, step)
                    timings.append((perf_counter_ns() - before) / 1e6)
                return timings
            with ThreadPoolExecutor(max_workers=len(clients)) as pool:
                handler.handle = timed
                try:
                    jobs = [pool.submit(worker, i) for i in range(len(clients))]
                    start = perf_counter_ns()
                    gate.wait()
                    times = [job.result() for job in jobs]
                    elapsed = (perf_counter_ns() - start) / 1e9
                finally:
                    handler.handle = original
            writes = sorted(x for group in times[readers:] for x in group)
            with host.lock:
                for i in range(readers):
                    assert db.conn.execute("SELECT read_to=newest FROM private_chat_contacts WHERE player=? AND peer=?",
                                           (players[i], players[i + readers])).fetchone() == (1,)
                for i in range(readers, len(clients)):
                    assert db.get_players_info(players[i], "sign")[0] == f"Sig{i}step{rounds-1}"
            return {"readers": readers, "writers": readers, "rounds": rounds, "legacy": legacy,
                    "requests_per_second": round(len(clients) * rounds / elapsed, 1),
                    "history_handler_p50_us": round(sorted(locked_us)[len(locked_us)//2], 2),
                    "write_p95_ms": round(writes[ceil(len(writes)*.95)-1], 3),
                    "history_sha256": sha256(b"".join(expected)).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, default=Path(__file__).resolve().parents[1] / "OverField-Server")
    parser.add_argument("--assets", type=Path, help="hydrated server with resources and vendor, defaults to --server")
    parser.add_argument("--readers", type=int, default=4)
    parser.add_argument("--rounds", type=int, default=96)
    parser.add_argument("--legacy", action="store_true", help="install a different public label for each native role")
    args = parser.parse_args()
    if not 1 <= args.readers <= 12 or args.rounds <= 0:
        parser.error("Choose 1–12 readers and positive rounds")
    print(json.dumps(measure(args.server.resolve(), (args.assets or args.server).resolve(),
                             args.readers, args.rounds, args.legacy)))
