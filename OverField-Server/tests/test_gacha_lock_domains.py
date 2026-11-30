"""Exercise gacha commit visibility and native sequence ordering during public movement."""
import argparse
from contextlib import closing, ExitStack
from pathlib import Path
import select
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from realm_gacha import configure, defaults
from test_game_realm import join_after_intro, login
from test_native_chat import barrier
from test_native_gacha_atomicity import balance, set_balance
from test_native_movement_batch import movement
from utils import db


def snapshot(conn, pid):
    tables = ("items", "items_s", "characters", "gacha_record", "gacha_guarantee")
    state = {name: conn.execute(f"SELECT * FROM {name} WHERE player_id=? ORDER BY rowid", (pid,)).fetchall()
             for name in tables}
    state["rewards"] = conn.execute("""SELECT r.* FROM private_gacha_rewards r JOIN gacha_record g
        ON g.id=r.record_id WHERE g.player_id=? ORDER BY g.id""", (pid,)).fetchall()
    state["counts"] = conn.execute("SELECT pool,pulls FROM private_gacha_counts WHERE player=? ORDER BY pool",
                                   (pid,)).fetchall()
    return state


def run(state, resources):
    owner = LocalIdentity(state / "identity.sqlite3")
    settings = defaults()
    next(pool for pool in settings["pools"] if pool["id"] == 2000)["sr_pity"] = 0
    configure(state, settings)
    host = LocalGameService(owner, state, resources, port=0)
    host.start()
    with ExitStack() as stack:
        stack.callback(host.stop)
        players = []
        for name in ("DrawOwner", "DrawObserver"):
            profile = owner.create_profile(name)
            sock, _, pid = login(host.port, owner.issue_ticket(*profile))
            stack.enter_context(sock)
            join_after_intro(sock)
            players.append((sock, pid))
        for sock, _ in players:
            barrier(sock)
            sock.settimeout(5)
        (drawer, pid), (mover, actor) = players
        with host.lock, db.conn:
            session = next(s for s in host.active.values() if s.player_id == pid)
            set_balance(pid, 104, 30)
            assert db.conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
            db.conn.execute("CREATE TEMP TABLE lock_parent(id INTEGER PRIMARY KEY)")
            db.conn.execute("CREATE TEMP TABLE lock_child(id INTEGER REFERENCES lock_parent(id) "
                            "DEFERRABLE INITIALLY DEFERRED)")
        reader = stack.enter_context(closing(sqlite3.connect(state / "game.sqlite", isolation_level=None, timeout=1)))
        sequences = {}

        def read(sock):
            header, raw = receive(sock)
            if header.seq_id:
                if sock in sequences:
                    assert header.seq_id == sequences[sock] + 1, (header.msg_id, header.seq_id, sequences[sock])
                sequences[sock] = header.seq_id
            return header, raw

        def check_movement(pos, recipients):
            movement(mover, pos=pos)
            for sock in recipients:
                while True:
                    header, raw = read(sock)
                    assert header.msg_id not in (MsgId.PackNotice, MsgId.GachaRsp), "Uncommitted draw escaped"
                    if header.msg_id == MsgId.PlayerSceneSyncDataNotice:
                        records = pb.PlayerSceneSyncDataNotice.FromString(raw).data
                        assert [(p.player_id, c.pos.x) for p in records for entry in p.data
                                for c in entry.char_recorder_data_lst] == [(actor, pos)]
                        break

        check_movement(160, (drawer, mover))  # Anchor both sequence counters before racing the draw.
        handler = host.handlers[MsgId.GachaReq]
        original = handler.handle
        body = pb.GachaReq(gacha_id=2000, is_single=False).SerializeToString()

        def held_draw(packet, fail):
            before = snapshot(reader, pid)
            inserted, resume = Event(), Event()

            def wait_before_commit(s, data, packet_id):
                result = original(s, data, packet_id)
                assert db.conn.in_transaction
                assert db.get_total_gacha_num(pid, 2000) == len(before["gacha_record"]) + 10
                if fail:
                    db.conn.execute("INSERT INTO lock_child VALUES(1)")
                inserted.set()
                assert resume.wait(15), "Draw did not resume"
                return result

            with patch.object(handler, "handle", side_effect=wait_before_commit), \
                    patch("private_gacha.outcome", return_value=(10040, 1)):
                try:
                    drawer.sendall(encode(MsgId.GachaReq, body, packet))
                    assert inserted.wait(5), "Draw did not reach its uncommitted ten-pull"
                    check_movement(packet, (drawer, mover))
                    assert not select.select([drawer], [], [], .05)[0], "Unexpected packet before COMMIT"
                    assert snapshot(reader, pid) == before
                finally:
                    resume.set()
            return before

        def response(packet):
            packs = []
            while True:
                header, raw = read(drawer)
                if header.msg_id == MsgId.PackNotice:
                    packs.append(pb.PackNotice.FromString(raw))
                if header.msg_id == MsgId.GachaRsp:
                    assert header.packet_id == packet
                    return pb.GachaRsp.FromString(raw), packs

        held_draw(51, False)
        result, packs = response(51)
        assert result.status == pb.StatusCode_OK and len(result.items) == 10 and len(packs) == 1
        assert [i.main_item.base_item.num for i in packs[0].items if i.main_item.item_id == 104] == [20]
        settled = snapshot(reader, pid)
        assert len(settled["gacha_record"]) == len(settled["rewards"]) == 10
        drawer.sendall(encode(MsgId.GachaReq, body, 51))
        assert response(51) == (result, []) and snapshot(reader, pid) == settled

        assert held_draw(52, True) == settled
        try:
            while True:
                header, _ = read(drawer)
                assert header.msg_id not in (MsgId.PackNotice, MsgId.GachaRsp), "Rolled-back draw escaped"
        except (EOFError, ConnectionResetError):
            pass  # The native server closes the failed storage session.
        assert snapshot(reader, pid) == settled
        with host.lock:
            assert balance(pid, 104) == 20 and db.get_total_gacha_num(pid, 2000) == 10
            assert not db.conn.execute("SELECT id FROM lock_child").fetchall()
            assert set(session.gacha_receipts) == {(51, 2000, False)}
            assert session.sequence == sequences[drawer] + 1
        check_movement(190, (mover,))
    print("PASS movement overtakes uncommitted ten-pulls, contiguous native sequences, commit-only rewards, "
          "idempotent replay and rollback of inventory, history and pity.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as folder:
        run(Path(folder), parser.parse_args().resources)
