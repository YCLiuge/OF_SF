"""Run the optional equipment page processes through native realm frames and real WAL commits."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from inventory_read_workers import InventoryReadWorkers
from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import MAX_BODY, encode, receive
from local_identity import LocalIdentity
from save_import_service import restore_prior
from test_game_realm import login, join_after_intro
from test_inventory_projection import blob, RPC
from test_observed_initialization import call
from utils import db, inventory_index


def wait_ready(pool):
    deadline = monotonic() + 10
    while not all(shard.ready for shard in pool.shards):
        assert monotonic() < deadline, "read process did not become ready"
        sleep(0.01)


def revision_lifecycle(root):
    # An existing save with clean projected rows has no historical revision records.
    file = root / "legacy.sqlite"
    with closing(sqlite3.connect(file)) as writer, closing(sqlite3.connect(file)) as external:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("""CREATE TABLE items_s(player_id INTEGER, instance_id INTEGER, item_detail_blob BLOB,
                          PRIMARY KEY(player_id, instance_id))""")
        original = blob("weapon", 101, 1)
        with writer:
            writer.execute("INSERT INTO items_s VALUES(7,1,?)", (original,))
        inventory_index.setup(writer)
        inventory_index.page(writer, 7, "weapon", None, 0, 1)
        configure = inventory_index.configure_revisions
        def tokens():
            return tuple(inventory_index.role_revision(external, pid) for pid in (7, 8))
        configure(writer, False)
        assert not writer.execute("SELECT 1 FROM sqlite_schema WHERE name='private_inventory_epoch'").fetchone()
        configure(writer, True)
        assert not writer.in_transaction
        first = tokens()
        revision, (_, rows) = inventory_index.committed_page(external, 7, "weapon", None, 0, 1, with_revision=True)
        assert rows == [(original,)] and revision == first[0]
        external.execute("UPDATE items_s SET item_detail_blob=item_detail_blob")
        external.commit()
        assert tokens() == first
        external.execute("UPDATE items_s SET item_detail_blob=?", (blob("armor", 201, 1),))
        assert tokens()[0] != first[0] and tokens()[1] == first[1]
        assert inventory_index.role_revision(writer, 7) == first[0]
        external.rollback()
        assert tokens() == first
        with external:
            external.execute("UPDATE items_s SET player_id=8")
        moved = tokens()
        assert all(x != y for x, y in zip(first, moved))
        with external:
            external.execute("UPDATE items_s SET instance_id=2")
        renamed = tokens()
        assert renamed[0] == moved[0] and renamed[1] != moved[1]
        # A logical archive restore can delete and recreate the same owner/key/blob.
        with external:
            restore_prior(external, 8, "items_s", 2, None)
            restore_prior(external, 7, "items_s", 1, original)
        restored = tokens()
        assert restored[0] not in (first[0], moved[0]) and restored[1] != renamed[1]
        with closing(sqlite3.connect(root / "backup.sqlite")) as backup:
            writer.backup(backup)
            configure(backup, True)
            assert inventory_index.role_revision(backup, 7) != restored[0]
        # Disabling drops every write trigger. An untracked mutation costs no revision write.
        configure(writer, False)
        assert tokens() == (None, None)
        assert not writer.execute("""SELECT name FROM sqlite_schema WHERE type='trigger'
            AND name GLOB 'private_inventory_revision_*'""").fetchall()
        before = external.execute("SELECT * FROM private_inventory_revision ORDER BY player_id").fetchall()
        with external:
            external.execute("DELETE FROM items_s")
        assert external.execute("SELECT * FROM private_inventory_revision ORDER BY player_id").fetchall() == before
        configure(writer, True)
        assert all(x != y for x, y in zip(restored, tokens()))
        # Enclosing transactions retain control of source rows and optional schema changes.
        writer.execute("BEGIN")
        configure(writer, False)
        assert writer.in_transaction and inventory_index.role_revision(writer, 7) is None
        writer.rollback()
        assert inventory_index.role_revision(writer, 7) == tokens()[0]
    # A failed optional migration rolls back its DDL and leaves the realm on its original handler.
    with closing(sqlite3.connect(root / "missing-source.sqlite")) as damaged:
        damaged.execute("PRAGMA journal_mode=WAL")
        with patch.dict("os.environ", {"OF_INVENTORY_READ_WORKERS": "1"}), patch(
                "inventory_read_workers._log.warning") as warning:
            assert InventoryReadWorkers.configured(file, damaged) is None
            warning.assert_called_once()
        assert not damaged.in_transaction
        assert not damaged.execute("SELECT 1 FROM sqlite_schema WHERE name='private_inventory_epoch'").fetchone()


def verify_revision(host, sock, session, first):
    # Queue another request on the same socket while the old snapshot is held.
    # After a WAL commit the worker response must be discarded, then the usual
    # handler repairs the dirty index before replying in the original packet order.
    pool = host.inventory_readers
    read = pool.read
    def next_response():
        # Native pushes (including furniture unlocks after ping) have packet
        # ID zero. Preserve and assert the order of all request responses.
        for _ in range(150):
            header, body = receive(sock)
            if header.packet_id:
                return header, body
        raise AssertionError("No inventory or ping response after server notices")

    for mutation in ("other-owner", "commit", "challenge"):
        captured = Event()
        resume = Event()

        def hold(*args):
            data = read(*args)
            assert data
            captured.set()
            assert resume.wait(5)
            return data

        with patch.object(pool, "read", side_effect=hold), patch.object(
                host, "_dispatch_gameplay", wraps=host._dispatch_gameplay) as fallback:
            sock.sendall(encode(MsgId.GetWeaponReq, pb.GetWeaponReq(end_index=128).SerializeToString(), 401)
                         + encode(MsgId.PlayerPingReq, pb.PlayerPingReq(client_time_ms=987).SerializeToString(), 402))
            try:
                assert captured.wait(5)
                with host.lock:
                    if mutation == "other-owner":
                        with db.conn:
                            db.conn.execute("INSERT INTO players(player_id) VALUES(?)", (770001,))
                            db.conn.execute("INSERT INTO items_s VALUES (?,?,?)",
                                            (770001, 1, blob("weapon", 101, 1)))
                    elif mutation == "commit":
                        with db.conn:
                            db.conn.execute("INSERT INTO items_s VALUES (?,?,?)",
                                            (session.player_id, 770000, blob("weapon", 101, 770000)))
                    else:
                        session.action_challenge = True
            finally:
                resume.set()
            try:
                h, body = next_response()
                assert (h.msg_id, h.packet_id) == (MsgId.GetWeaponRsp, 401), (mutation, h.msg_id, h.packet_id)
                reply = pb.GetWeaponRsp.FromString(body)
                if mutation == "other-owner":
                    assert reply.SerializeToString() == first.SerializeToString()
                elif mutation == "commit":
                    assert reply.status == pb.StatusCode_OK and reply.total_num == first.total_num + 1
                else:
                    assert reply.status == pb.StatusCode_PLAYER_OPERATION_LOCKED
                h, body = next_response()
                assert (h.msg_id, h.packet_id) == (MsgId.PlayerPingRsp, 402)
                assert pb.PlayerPingRsp.FromString(body).client_time_ms == 987
            finally:
                with host.lock:
                    session.action_challenge = False
            bag_fallbacks = [entry for entry in fallback.call_args_list if entry.args[1] == MsgId.GetWeaponReq]
            assert len(bag_fallbacks) == int(mutation != "other-owner")


def check_requests(host, sock, session):
    pool = host.inventory_readers
    wait_ready(pool)
    with host.lock, db.conn:
        for n, kind in enumerate(RPC):
            start = 500000 + n * 10000
            db.conn.executemany("INSERT INTO items_s VALUES (?,?,?)", (
                (session.player_id, i, blob(kind, 101, i)) for i in range(start, start + 150)))
        inventory_index.page(db.conn, session.player_id, "weapon", None, 0, 1)

    def request(kind="weapon", **options):
        return call(sock, "Get" + kind.title(), **{"end_index": 128, **options})

    # Byte-for-byte agreement with the single-process wire handler, for all
    # equipment types. Prohibit that handler on the second native request.
    baseline = {}
    for kind, (_, _, field) in RPC.items():
        with patch.object(host, "_read_worker_page", return_value=False):
            baseline[kind] = request(kind)
        with patch.object(host, "_dispatch_gameplay", side_effect=AssertionError("unexpected fallback")):
            fresh = request(kind)
        assert len(getattr(fresh, field)) == 128 and fresh.status == pb.StatusCode_OK
        assert fresh.SerializeToString() == baseline[kind].SerializeToString()

    with patch.object(pool, "read", side_effect=AssertionError("ineligible worker request")):
        for fields in ({"end_index": 20}, {"end_index": 0}, {"end_index": 513}, {"weapon_system_type": 1}):
            assert request(**fields).status == pb.StatusCode_OK
    with patch("realm_uids.outgoing_revision", side_effect=(10, 11)), patch.object(
            host, "_dispatch_gameplay", wraps=host._dispatch_gameplay) as fallback:
        assert request() == baseline["weapon"] and fallback.call_count == 1

    # An old save may contain an unexpectedly large instance field. Refuse the
    # result at the child boundary without writing the oversized body to the pipe.
    large = pb.ItemDetail()
    large.main_item.pet.name = "x" * MAX_BODY
    with host.lock, db.conn:
        db.conn.execute("INSERT INTO items_s VALUES (?,?,?)", (session.player_id, -1, large.SerializeToString()))
        inventory_index.page(db.conn, session.player_id, "pet", None, 0, 1)
    assert pool.read(session.player_id, "pet", 0, 128) is None
    with host.lock, db.conn:
        db.conn.execute("DELETE FROM items_s WHERE player_id=? AND instance_id=-1", (session.player_id,))
    assert pool.read(session.player_id, "pet", 0, 128)

    with host.lock, db.conn:
        db.conn.execute("INSERT INTO items_s VALUES (?,?,?)", (session.player_id, 760000, blob("armor", 201, 760000)))
    assert pool.read(session.player_id, "armor", 0, 128) is None
    assert request("armor").total_num == baseline["armor"].total_num + 1
    assert pool.read(session.player_id, "armor", 0, 128)
    verify_revision(host, sock, session, baseline["weapon"])

    shard = pool.shards[session.player_id % len(pool.shards)]
    expected = request()
    with shard.slot, patch.object(host, "_dispatch_gameplay", wraps=host._dispatch_gameplay) as fallback:
        assert request() == expected and fallback.call_count == 1

    # An unresponsive child can leave a partial frame in the pipe. Deadline
    # expiry must release the client to the original handler and retire the pipe.
    proc = shard.process
    slow = Event()
    original = proc.stdout

    class StalledPipe:
        def read(self, size):
            slow.wait(3)
            return original.read(size)

        def close(self):
            original.close()

    with patch.object(proc, "stdout", StalledPipe()):
        try:
            with patch.object(host, "_dispatch_gameplay", wraps=host._dispatch_gameplay) as fallback:
                start = monotonic()
                assert request() == expected and fallback.call_count == 1
                assert monotonic() - start < 2
        finally:
            slow.set()
        wait_ready(pool)
    assert proc.poll() is not None and shard.process is not proc
    with patch.object(host, "_dispatch_gameplay", side_effect=AssertionError("worker did not recover")):
        assert request() == expected
    # An independently terminated process fails the current request over too.
    proc = shard.process
    proc.kill()
    proc.wait()
    assert request() == expected


def run(root, resources):
    revision_lifecycle(root)
    identity = LocalIdentity(root / "identity.sqlite3")
    slot, key = identity.create_profile("分页测试")
    with patch.dict("os.environ", {"OF_INVENTORY_READ_WORKERS": "0"}):
        assert InventoryReadWorkers.configured(None, None) is None
    with patch.dict("os.environ", {"OF_INVENTORY_READ_WORKERS": "2"}), closing(sqlite3.connect(":memory:")) as memory:
        assert InventoryReadWorkers.configured(None, memory) is None
        host = LocalGameService(identity, root, resources, port=0)
        host.start()
        try:
            pool = host.inventory_readers
            sock, _, _ = login(host.port, identity.issue_ticket(slot, key))
            with sock:
                join_after_intro(sock)
                session = host.active[slot]
                check_requests(host, sock, session)
            children = [shard.process for shard in pool.shards if shard.process is not None]
        finally:
            host.stop()
        assert all(proc.poll() is not None for proc in children)
        assert all(not shard.thread.is_alive() for shard in pool.shards)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as tmp:
        run(Path(tmp), parser.parse_args().resources)
    print("PASS optional inventory read processes: native pages, WAL invalidation, action freeze, FIFO and recovery.")
