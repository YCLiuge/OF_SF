"""Exercise native profile batches with concurrent movement, savepoint and commit failures."""
import argparse
from contextlib import closing, ExitStack
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import receive
from local_identity import LocalIdentity
from test_chat_lock_domains import send, through
from test_game_realm import join_after_intro, login
from test_native_chat import barrier
from test_native_movement_batch import movement
from test_observed_initialization import call
from utils import db


REPLIES = {MsgId.ChangeHeadRsp, MsgId.ChangeSignRsp, MsgId.SetArchiveInfoRsp}


def submit_together(host, packet, requests):
    with host.storage_lock:
        deadline = monotonic() + 5
        for index, (sock, name, fields) in enumerate(requests, 1):
            send(sock, name + "Req", packet, **fields)
            while True:
                with host.profile_writes.lock:
                    if len(host.profile_writes.rooms.get(None, ())) == index:
                        break
                assert monotonic() < deadline, "Request did not reach the shared profile queue"
                sleep(.001)


def expect_disconnect(sock):
    try:
        while True:
            head, _ = receive(sock)
            assert head.msg_id not in REPLIES, "A rolled-back profile response reached the client"
    except (EOFError, ConnectionResetError):
        pass


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    host = LocalGameService(identity, state, resources, port=0)
    host.start()
    with ExitStack() as stack:
        stack.callback(host.stop)
        sockets, sessions = [], []
        for name in ("BadHead", "GoodHead", "Signature", "Archive", "Observer"):
            account = identity.create_profile(name)
            sock, _, _ = login(host.port, identity.issue_ticket(*account))
            sockets.append(stack.enter_context(sock))
            join_after_intro(sock)
            sessions.append(host.active[account[0]])
        for sock in sockets:
            barrier(sock)
            sock.settimeout(5)
        bad, head, sign, archive, mover = sockets
        bad_s, head_s, sign_s, archive_s, mover_s = sessions
        key = "profile-lock"
        assert call(archive, "SetArchiveInfo", key=key, value="initial").status == pb.StatusCode_OK
        with host.storage_lock:
            db.conn.executescript("""
                CREATE TEMP TABLE profile_parent(id INTEGER PRIMARY KEY);
                CREATE TEMP TABLE profile_child(id INTEGER REFERENCES profile_parent(id) DEFERRABLE INITIALLY DEFERRED);
                CREATE TEMP TABLE profile_fault(id INTEGER);
                CREATE TEMP TRIGGER fail_profile AFTER INSERT ON profile_fault
                    BEGIN SELECT RAISE(FAIL,'injected profile failure'); END;
            """)
            assert db.conn.execute("PRAGMA foreign_keys").fetchone() == (1,)

        def values(conn):
            return conn.execute("""SELECT b.head, h.head, s.sign, a.value FROM players b, players h,
                players s, private_archive a WHERE b.player_id=? AND h.player_id=? AND s.player_id=?
                AND a.player_id=? AND a.key=?""",
                (bad_s.player_id, head_s.player_id, sign_s.player_id, archive_s.player_id, key)).fetchone()

        def committed():
            with closing(sqlite3.connect(state / "game.sqlite", timeout=1)) as reader:
                return values(reader)

        head_handler = host.handlers[MsgId.ChangeHeadReq]
        do_head = head_handler.handle
        before_fault = []
        head_attempts = {}

        def fault_after_callback(session, body, packet_id):
            if session is head_s:
                head_attempts.setdefault(packet_id, []).append(
                    (values(db.conn), committed(), session.avatar_id, any(s.commit_callbacks for s in sessions),
                     db.conn.execute("SELECT count(*) FROM profile_child").fetchone()[0]))
            do_head(session, body, packet_id)
            if session is bad_s:
                # Fail after both the real callback and its native reply were staged.
                before_fault.append((session.avatar_id, values(db.conn)[0], bool(session.commit_callbacks)))
                db.conn.execute("INSERT INTO profile_fault VALUES(1)")

        stack.enter_context(patch.object(head_handler, "handle", side_effect=fault_after_callback))
        archive_handler = host.handlers[MsgId.SetArchiveInfoReq]
        do_archive = archive_handler.handle
        for packet, chosen in ((71, 9005), (72, 9404)):
            fail_commit = packet == 72
            before = committed()
            cached = (bad_s.avatar_id, head_s.avatar_id)
            text, preference = f"signature{packet}", f"archive{packet}"
            expected = (before[0], chosen, text, preference)
            survivors = (*expected[:3], before[3])
            archive_attempts = []
            entered, resume, retried = Event(), Event(), Event()

            def pause_last(session, body, packet_id):
                archive_attempts.append((committed(), any(s.commit_callbacks for s in sessions)))
                do_archive(session, body, packet_id)
                assert db.conn.in_transaction and values(db.conn) == expected
                if fail_commit:
                    db.conn.execute("INSERT INTO profile_child VALUES(1)")
                    if len(archive_attempts) == 2:
                        retried.set()
                entered.set()
                assert resume.wait(10), "Profile write did not resume"

            requests = [(head, "ChangeHead", {"head": chosen}), (sign, "ChangeSign", {"sign": text}),
                        (archive, "SetArchiveInfo", {"key": key, "value": preference})]
            if not fail_commit:
                # Fail after the good head has already staged its callback and reply.
                requests.insert(1, (bad, "ChangeHead", {"head": chosen}))
            with patch.object(archive_handler, "handle", side_effect=pause_last):
                try:
                    submit_together(host, packet, requests)
                    assert entered.wait(5), "Profile batch did not reach its last uncommitted write"
                    movement(mover, pos=packet)
                    for sock in [s for s, _, _ in requests] + [mover]:
                        frames = through(sock, MsgId.PlayerSceneSyncDataNotice)
                        assert not any(kind in REPLIES for kind, _ in frames)
                        record = pb.PlayerSceneSyncDataNotice.FromString(frames[-1][1]).data[0]
                        assert (record.player_id, record.data[0].char_recorder_data_lst[0].pos.x) == (mover_s.player_id, packet)
                    assert committed() == before and (bad_s.avatar_id, head_s.avatar_id) == cached
                finally:
                    resume.set()
                if fail_commit:
                    assert retried.wait(5), "Rolled-back writes did not retry individually"

            for sock, name, fields in requests:
                if sock is bad or fail_commit and sock is archive:
                    expect_disconnect(sock)
                else:
                    reply = name + "Rsp"
                    frames = through(sock, getattr(MsgId, reply), packet)
                    decoded = getattr(pb, reply).FromString(frames[-1][1])
                    assert decoded.status == pb.StatusCode_OK
                    assert all(getattr(decoded, field) == value for field, value in fields.items())
                    send(sock, "PlayerPingReq", 170, client_time_ms=packet)
                    tail = through(sock, MsgId.PlayerPingRsp, 170)
                    assert [kind for kind, _ in frames + tail if kind in REPLIES] == [getattr(MsgId, reply)]
            assert committed() == (survivors if fail_commit else expected)
            assert (bad_s.avatar_id, head_s.avatar_id) == (cached[0], chosen)
            assert not any(s.commit_callbacks for s in sessions)
            # Both statement and deferred-commit failures roll back the first good
            # write completely before replay. It updated its cache and replied once.
            assert head_attempts[packet] == [(before, before, cached[1], False, 0)] * 2
            if fail_commit:
                # At the archive's retry the two valid writes are independently durable.
                assert archive_attempts == [(before, False), (survivors, False)]
            else:
                assert before_fault == [(cached[0], chosen, True)]
        with host.storage_lock:
            assert db.conn.execute("SELECT * FROM profile_fault").fetchall() == []
            assert db.conn.execute("SELECT * FROM profile_child").fetchall() == []
    print("PASS native profile batches, concurrent movement, isolated statement failure and ordered retry after rollback.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as folder:
        run(Path(folder), parser.parse_args().resources)
