"""A first native login consumes the latest birthday alongside a concurrent identity writer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from test_game_realm import join, join_after_intro, login, next_msg
from test_native_movement_batch import movement
from utils import db


def check_movement_during_admission(host, identity, mover, uid, root):
    slot, key = identity.create_profile("同时入场")
    ticket = identity.issue_ticket(slot, key)
    prepared, resume = Event(), Event()
    original = host._prepare_role
    def pause(*args):
        result = original(*args)
        prepared.set()
        assert resume.wait(5)
        return result

    with patch.object(host, "_prepare_role", pause), ThreadPoolExecutor(1) as worker:
        incoming = worker.submit(login, host.port, ticket)
        try:
            assert prepared.wait(5)
            movement(mover, pos=701)
            notice = next_msg(mover, MsgId.PlayerSceneSyncDataNotice, pb.PlayerSceneSyncDataNotice)
            rec, = notice.data
            assert rec.player_id == uid and rec.data[0].char_recorder_data_lst[0].pos.x == 701
            with closing(sqlite3.connect(root / "game.sqlite")) as reader:
                assert reader.execute("SELECT 1 FROM private_slots WHERE slot=?", (slot,)).fetchone() is None
        finally:
            resume.set()
        new, _, _ = incoming.result(timeout=5)
        with new:
            join(new)


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    slot, key = identity.create_profile("首次登录")
    host = LocalGameService(identity, root, resources, port=0)
    host.start()
    try:
        with closing(sqlite3.connect(identity.path, timeout=0.2, check_same_thread=False)) as writer:
            assert writer.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            writer.execute("INSERT INTO realm_first_profiles VALUES(?,?)", (slot, "2000-01-01"))
            writer.commit()
            ticket = identity.issue_ticket(slot, key)
            birthday = "2000-02-29"
            commits = []
            initialize = db.init_player

            def reserve_after_init(pid):
                initialize(pid)
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE realm_first_profiles SET birthday=? WHERE slot=?", (birthday, slot))

            def commit_before_delete(statement):
                if statement.startswith("DELETE FROM authority.realm_first_profiles") and writer.in_transaction:
                    try:
                        writer.commit()
                        commits.append("ok")
                    except sqlite3.OperationalError as error:
                        # sqlite3 ignores exceptions from trace callbacks. Report them in the test thread.
                        commits.append(error.sqlite_errorname)
                        writer.rollback()

            with patch.object(db, "init_player", reserve_after_init):
                with host.lock:
                    db.conn.set_trace_callback(commit_before_delete)
                try:
                    sock, _, pid = login(host.port, ticket)
                finally:
                    with host.lock:
                        db.conn.set_trace_callback(None)
            with sock:
                assert commits == ["ok"], commits
                assert join(sock)[0].birthday == birthday
                assert writer.execute("SELECT birthday FROM realm_first_profiles WHERE slot=?", (slot,)).fetchone() is None
                assert login(host.port, ticket) is None
            with host.slot_available:
                assert host.slot_available.wait_for(lambda: slot not in host.active, timeout=5)
            again, _, same = login(host.port, identity.issue_ticket(slot, key))
            with again:
                assert same == pid and join_after_intro(again)[0].birthday == birthday
                check_movement_during_admission(host, identity, again, pid, root)
    finally:
        host.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().resources)
    print("PASS first-login identity write, reserved birthday, single-use ticket and reconnect.")
