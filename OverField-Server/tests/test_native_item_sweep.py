"""Exercise both material acquisition buttons and ensure price, progress and replay agree."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_gameplay_transaction import StackChanges
from private_part_time import record
from private_recovery import read_vitality
from test_native_events import rpc
from test_native_gacha import call
from test_game_realm import login, join_after_intro
from utils import db
from utils.pb_create import make_item


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    profile = identity.create_profile("材料测试")
    host = LocalGameService(identity, root, resources, port=0)

    def connect():
        sock, _, pid = login(host.port, identity.issue_ticket(*profile))
        join_after_intro(sock)
        return sock, pid

    def amount(pid, item):
        raw = db.get_item_detail(pid, item)
        return pb.ItemDetail.FromString(raw).main_item.base_item.num if raw else 0

    host.start()
    try:
        sock, pid = connect()
        with sock:
            with host.lock, db.conn:
                db.set_players_info(pid, "level", 10)
                db.set_players_info(pid, "exp", 0)
                for key, count in ((10, 20), (101, 0), (102, 1), (108, 3)):
                    db.set_item_detail(pid, make_item(key, count, pid).SerializeToString(), key)
            def sweep(seq, qty, vitality):
                return call(sock, "ItemSweep", seq, item_id=101, count=qty, is_sweep=vitality)
            assert sweep(10, 1, True).status == pb.StatusCode_BAD_REQ
            assert call(sock, "ItemSweep", 11, item_id=999999, count=1).status == pb.StatusCode_CFG_NOT_FOUND
            batch = sweep(12, 864, True)
            assert batch.status == pb.StatusCode_OK
            assert {i.main_item.item_id: i.main_item.base_item.num for i in batch.rewards} == {101:864, 1:60}
            assert sweep(12, 864, True) == batch
            assert sweep(13, 864, False).status == pb.StatusCode_ITEM_NOT_ENOUGH
            with host.lock:
                assert [amount(pid, i) for i in (10, 101, 102, 108)] == [14, 864, 1, 3]
                assert db.get_players_info(pid, "exp")[0] == 60
            stars = sweep(14, 432, False)
            assert stars.status == pb.StatusCode_OK and len(stars.rewards) == 1
            assert sweep(14, 432, False) == stars
        host.stop()
        host.start()
        sock, same = connect()
        with sock:
            with host.lock:
                assert pid == same
                assert [amount(pid, i) for i in (10, 101, 102, 108)] == [14, 1296, 0, 1]
                assert db.get_players_info(pid, "exp")[0] == 60

            clock = [1900000000]
            original_flush = StackChanges.flush

            def competing_credit(changes, notice):
                # The sweep already staged its delta. A second writer awards
                # gold in the same transaction and a vitality tick becomes due.
                additional = StackChanges(pid)
                additional.change(101, 77)
                original_flush(additional, pb.PackNotice())
                clock[0] += 600
                original_flush(changes, notice)

            with patch("private_recovery.seconds", side_effect=lambda: clock[0]):
                with host.lock, db.conn:
                    for count in (120, 20):
                        db.set_item_detail(pid, make_item(10, count, pid).SerializeToString(), 10)
                with (patch.object(StackChanges, "flush", autospec=True, side_effect=competing_credit),
                      patch("private_part_time.record", wraps=record) as progress):
                    fields = dict(item_id=101, count=864, is_sweep=True,
                                  notices={MsgId.PackNotice: pb.PackNotice})
                    settled, pack = rpc(sock, "ItemSweep", 20, **fields)
                    assert settled.status == pb.StatusCode_OK
                    assert {item.main_item.item_id: item.main_item.base_item.num
                            for message in pack for item in message.items}[10] == 15
                    assert rpc(sock, "ItemSweep", 20, **fields) == (settled, [])
                    assert [entry.args[2] for entry in progress.call_args_list if entry.args[1] == 80] == [6]
                with host.lock:
                    assert read_vitality(pid).main_item.base_item.num == 15
                    assert amount(pid, 101) == 1296 + 77 + 864
                    assert db.get_players_info(pid, "exp")[0] == 120

                before_flush, resume = Event(), Event()
                original_read = StackChanges.read

                def pause_after_balance(changes, item, **kwargs):
                    result = original_read(changes, item, **kwargs)
                    if item == 10 and not before_flush.is_set():
                        before_flush.set()
                        assert resume.wait(8)
                    return result

                # A native sweep holds its game write reservation before it
                # reads the wallet. Another SQLite connection cannot commit
                # a write between that read and the sweep's transaction.
                with (patch.object(StackChanges, "read", autospec=True, side_effect=pause_after_balance),
                      ThreadPoolExecutor(max_workers=1) as executor,
                      closing(sqlite3.connect(root / "game.sqlite", timeout=0)) as external):
                    outcome = executor.submit(call, sock, "ItemSweep", 21, item_id=101, count=432, is_sweep=True)
                    try:
                        assert before_flush.wait(8)
                        try:
                            with external:
                                external.execute("UPDATE items SET item_id=item_id WHERE 0")
                        except sqlite3.OperationalError as error:
                            assert error.sqlite_errorcode & 0xff == sqlite3.SQLITE_BUSY
                        else:
                            raise AssertionError("A competing SQLite connection obtained the game write lock")
                        with closing(sqlite3.connect(root / "identity.sqlite3", timeout=0)) as identity_writer:
                            with identity_writer:
                                identity_writer.execute("UPDATE profiles SET nickname=nickname WHERE 0")
                    finally:
                        resume.set()
                    assert outcome.result(timeout=8).status == pb.StatusCode_OK
                    # A retry after the sweep commits uses the newly persisted
                    # quantity, so the two credits both survive.
                    with external:
                        raw, = external.execute("SELECT item_detail_blob FROM items WHERE player_id=? AND item_id=101",
                                                (pid,)).fetchone()
                        coin = pb.ItemDetail.FromString(raw)
                        coin.main_item.base_item.num += 19
                        external.execute("UPDATE items SET item_detail_blob=? WHERE player_id=? AND item_id=101",
                                         (coin.SerializeToString(), pid))
                total = 1296 + 77 + 864 + 432 + 19
                with host.lock, db.conn:
                    assert amount(pid, 101) == total
                    assert read_vitality(pid).main_item.base_item.num == 12
                    db.set_item_detail(pid, make_item(10, 8, pid).SerializeToString(), 10)

                def consume_before_flush(changes, notice):
                    # A late adjustment within this same transaction makes
                    # the projected balance insufficient. It all rolls back.
                    db.conn.execute("UPDATE items SET item_detail_blob=? WHERE player_id=? AND item_id=10",
                                    (make_item(10, 4, pid).SerializeToString(), pid))
                    original_flush(changes, notice)

                with patch.object(StackChanges, "flush", autospec=True, side_effect=consume_before_flush):
                    rejected, pack = rpc(sock, "ItemSweep", 22, **fields)
                    assert rejected.status == pb.StatusCode_ITEM_NOT_ENOUGH and not rejected.rewards and not pack
                with host.lock:
                    assert read_vitality(pid).main_item.base_item.num == 8
                    assert amount(pid, 101) == total
                    assert db.get_players_info(pid, "exp")[0] == 150
    finally:
        host.stop()
    print("PASS native item sweep level tier, both currencies, reward deltas, overlapping credits, vitality tick, concurrent SQLite writer reservation, rollback, replay and restart.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as tmp:
        run(Path(tmp), parser.parse_args().resources)
