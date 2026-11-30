"""Exercise movement during an open chat transaction and verify channel and failure ordering."""
import argparse
from contextlib import closing, ExitStack
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
import private_chat
from test_game_realm import join_after_intro, login
from test_native_chat import barrier, history, texts
from test_native_movement_batch import movement
from utils import db


def send(sock, name, packet, **fields):
    message = getattr(pb, name)(**fields)
    sock.sendall(encode(getattr(MsgId, name), message.SerializeToString(), packet))


def through(sock, target, packet=None):
    frames = []
    while True:
        head, raw = receive(sock)
        frames.append((head.msg_id, raw))
        if head.msg_id == target and (packet is None or head.packet_id == packet):
            return frames


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    host = LocalGameService(identity, state, resources, port=0)
    host.start()
    with ExitStack() as stack:
        stack.callback(host.stop)
        players = []
        for name in ("ChatSender", "ChatSwitcher", "ChatMover"):
            profile = identity.create_profile(name)
            sock, _, pid = login(host.port, identity.issue_ticket(*profile))
            stack.enter_context(sock)
            join_after_intro(sock)
            players.append((sock, pid))
        for sock, _ in players:
            barrier(sock)
            sock.settimeout(5)
        (sender, origin), (switcher, other), (mover, actor) = players
        reader = stack.enter_context(closing(sqlite3.connect(state / "game.sqlite", timeout=1)))
        inserted, resume, switching = Event(), Event(), Event()
        original_append = private_chat.append_text
        original_dispatch = host._dispatch

        def paused_append(session, prepared):
            result = original_append(session, prepared)
            if session.player_id == origin:
                assert db.conn.in_transaction
                inserted.set()
                assert resume.wait(15), "Chat append did not resume"
            return result

        def observe_switch(session, msg_id, packet_id, body):
            if session.player_id == other and msg_id == MsgId.ChangeChatChannelReq:
                switching.set()
            return original_dispatch(session, msg_id, packet_id, body)

        world = private_chat.WORLD
        with patch.object(private_chat, "append_text", side_effect=paused_append), \
                patch.object(host, "_dispatch", side_effect=observe_switch):
            try:
                send(sender, "SendChatMsgReq", 41, type=world, text="before switch")
                assert inserted.wait(5), "Plain chat did not enter its storage transaction"
                send(switcher, "ChangeChatChannelReq", 42, channel_id=2)
                assert switching.wait(5), "Channel switch did not reach the host"
                movement(mover, pos=417)
                for sock, _ in players:
                    frames = through(sock, MsgId.PlayerSceneSyncDataNotice)
                    assert not texts(frames)
                    assert not any(mid in (MsgId.ChangeChatChannelRsp, MsgId.SendChatMsgRsp) for mid, _ in frames)
                    record = pb.PlayerSceneSyncDataNotice.FromString(frames[-1][1]).data
                    assert [(p.player_id, c.pos.x) for p in record for entry in p.data
                            for c in entry.char_recorder_data_lst] == [(actor, 417)]
                assert reader.execute("SELECT count(*) FROM private_chat_messages").fetchone() == (0,)
            finally:
                resume.set()

        frames = through(sender, MsgId.SendChatMsgRsp, 41)
        rsp = pb.SendChatMsgRsp.FromString(frames[-1][1])
        assert rsp.status == pb.StatusCode_OK and rsp.text == "before switch" and not texts(frames)
        switched = through(switcher, MsgId.ChangeChatChannelRsp, 42)
        assert texts(switched) == [(world, origin, "before switch")]
        assert pb.ChangeChatChannelRsp.FromString(switched[-1][1]).channel_id == 2
        later = barrier(switcher)
        assert not history(later, world) and not texts(later)
        assert texts(barrier(mover)) == [(world, origin, "before switch")]
        send(switcher, "ChangeChatChannelReq", 43, channel_id=1)
        assert not texts(through(switcher, MsgId.ChangeChatChannelRsp, 43))
        restored = barrier(switcher)
        assert history(restored, world) == ["before switch"] and not texts(restored)
        assert reader.execute("SELECT count(*) FROM private_chat_messages").fetchone() == (1,)

        # FAIL in an AFTER trigger leaves the inserted row in the transaction until
        # the caller rolls it back. Another connection's successful send must survive.
        near = private_chat.NEAR
        with host.storage_lock:
            db.conn.execute(f"""CREATE TEMP TRIGGER fail_one_chat AFTER INSERT ON private_chat_messages
                WHEN NEW.author={origin} AND NEW.kind={near}
                BEGIN SELECT RAISE(FAIL,'forced chat storage failure'); END""")
            send(sender, "SendChatMsgReq", 44, type=near, text="rollback")
            send(switcher, "SendChatMsgReq", 45, type=near, text="survive")
            deadline = monotonic() + 5
            while True:
                with host.chat_rooms.lock:
                    if len(host.chat_rooms.rooms.get((near, 1), ())) == 2:
                        break  # Both messages will run in the same SQLite transaction.
                assert monotonic() < deadline, "Senders did not reach the same nearby channel"
                sleep(.001)
        try:
            rejected = through(sender, MsgId.SendChatMsgRsp, 44)
        except (EOFError, ConnectionResetError):
            pass  # The native connection closes on an unrecoverable storage error.
        else:
            assert pb.SendChatMsgRsp.FromString(rejected[-1][1]).status != pb.StatusCode_OK
        accepted = through(switcher, MsgId.SendChatMsgRsp, 45)
        response = pb.SendChatMsgRsp.FromString(accepted[-1][1])
        assert response.status == pb.StatusCode_OK and response.text == "survive"
        assert not texts(accepted + barrier(switcher))
        assert texts(barrier(mover)) == [(near, other, "survive")]
        rows = reader.execute("SELECT author,body FROM private_chat_messages ORDER BY seq")
        assert [(pid, pb.ChatMsgData.FromString(raw).text) for pid, raw in rows] == [
            (origin, "before switch"), (other, "survive")]
    print("PASS movement during an uncommitted chat write, channel switch ordering, history and isolated rollback.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as folder:
        run(Path(folder), parser.parse_args().resources)
