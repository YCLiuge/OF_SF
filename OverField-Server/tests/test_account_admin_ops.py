"""Verify live and offline account management, inventory mutations, deletion, and BiliBili/Steam channel checks."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

TESTS_DIR = Path(__file__).resolve().parent
SERVER_ROOT = TESTS_DIR.parent
for extra in (SERVER_ROOT / "app", SERVER_ROOT / "app/upstream", TESTS_DIR):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from native_account_seats import NativeAccountSeats
import realm_admin
import realm_accounts
from test_game_realm import join, login, next_msg
from test_observed_initialization import call


def check_instance_preview():
    from realm_account_admin import _instance_preview
    from utils import inventory_index

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("""CREATE TABLE items_s(player_id INTEGER, instance_id INTEGER, item_detail_blob BLOB,
                        PRIMARY KEY(player_id, instance_id))""")
        inventory_index.setup(conn)
        def put(key, kind):
            detail = pb.ItemDetail()
            getattr(detail.main_item, kind).instance_id = key
            conn.execute("INSERT INTO items_s VALUES(1,?,?)", (key, detail.SerializeToString()))
        for key in range(1, 309):
            put(key, "weapon")
        def preview(indexed):
            counts = dict(weapon=0, armor=0, other=0)
            rows = _instance_preview(conn, 1, counts, indexed)
            return counts, [(key, kind) for key, info, kind in rows]
        expected = {"weapon":308, "armor":0, "other":0}, [(k,"weapon") for k in range(308,8,-1)]
        assert preview(False) == preview(True) == expected
        inventory_index.page(conn, 1, "weapon", (), 0, 0)
        assert preview(True) == expected
        put(309, "armor")
        conn.execute("INSERT INTO items_s VALUES(1,310,x'FF')")
        conn.execute("UPDATE items_s SET item_detail_blob=x'FF' WHERE player_id=1 AND instance_id=1")
        # Corrupt newest and oldest raw rows must be skipped without losing the 300th valid entry.
        expected = {"weapon":307, "armor":1, "other":0}, [(309,"armor")] + [(k,"weapon") for k in range(308,9,-1)]
        assert preview(True) == preview(False) == expected


def main():
    check_instance_preview()
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    args = parser.parse_args()

    # 1. Verify BiliBili & Steam channel verification bypass on NativeAccountSeats
    with TemporaryDirectory() as tmp:
        cdir = Path(tmp) / "Client"
        cdir.mkdir()
        (cdir / "launcher.exe").write_bytes(b"exe")
        (cdir / ".of-private-client.json").write_text("{}", encoding="utf-8")
        ident = LocalIdentity(Path(tmp) / "id.sqlite3")
        with patch.dict("os.environ", {"OF_ACCOUNT_NATIVE": "1", "OF_PRIVATE_CLIENT_EXE": str(cdir / "launcher.exe")}):
            seats = NativeAccountSeats.configured(ident, "127.0.0.1")
            assert seats is not None
            (cdir / "version").write_text("2026-10-21-14-05-50\n", encoding="utf-8")
            assert seats.requires_channel_verification() is True
            (cdir / "version").write_text("2026-10-21-14-06-13\n", encoding="utf-8")
            assert seats.requires_channel_verification() is False
            (cdir / "version").write_text("2026-10-24-12-00-58\n", encoding="utf-8")
            assert seats.requires_channel_verification() is False

    # 2. Verify live online item grant, count edit, instance unequip/removal, profile edit, kick, and full deletion
    with TemporaryDirectory() as tmp:
        state = Path(tmp) / "realm"
        state.mkdir()
        identity = LocalIdentity(state / "identity.sqlite3")
        realm_accounts.initialize(identity)
        reg = realm_accounts.register(
            identity,
            {"username": "bili_tester", "password": "test-password-123", "nickname": "樱庭测试员"},
            bind=False,
        )
        slot = reg["slot"]
        other = realm_accounts.register(
            identity,
            {"username": "peer_user", "password": "peer-password-123", "nickname": "重名占用者"},
            bind=False,
        )
        assert other["slot"] != slot

        game = LocalGameService(identity, state, args.resources, port=0)
        game.start()
        sock = None
        try:
            def call_admin(op, payload=None):
                return realm_admin.execute(state, op, payload or {}, lambda *a, **k: None, live_capacity=game.capacity, live_game=game)

            res = login(game.port, reg["ticket"])
            assert res is not None
            sock, _, _ = res
            with patch("local_game_service.time", wraps=time) as game_time:
                joined_at = int(time.time()) - 20
                game_time.time.return_value = joined_at
                join(sock)

            # Verify live online status in accounts.list, accounts.detail, and realm.telemetry
            listed = call_admin("accounts.list", {"query": "bili_tester"})
            assert listed["total"] == 1 and listed["accounts"][0]["is_online"] is True
            assert listed["accounts"][0]["last_login_time"] == joined_at
            tel = call_admin("realm.telemetry")
            assert tel["counts"]["online_characters"] >= 1
            never = next(row for row in tel["recent_players"] if row["account_ref"] == other["slot"])
            assert never["uid"] is None and never["last_active_time"] is None

            det = call_admin("accounts.detail", {"account_ref": slot})
            assert det["account"]["is_online"] is True
            assert det["account"]["has_character"] is True
            assert det["account"]["nickname"] == "樱庭测试员"
            uid = det["account"]["uid"]
            assert isinstance(uid, int) and uid > 0
            pid = det["account"]["player_id"]
            from utils import db
            first_seen = joined_at + 1
            with game.lock, db.conn:
                db.conn.execute("UPDATE referral_presence SET last_seen=? WHERE player=?", (first_seen, pid))
            with patch("local_game_service.time", wraps=time) as game_time:
                beat_at = joined_at + 10
                game_time.time.return_value = beat_at
                assert call(sock, "PlayerPing").status == pb.StatusCode_OK
            recent = call_admin("realm.telemetry")["recent_players"][0]
            assert recent["account_ref"] == slot and recent["last_active_time"] == beat_at
            assert call_admin("accounts.detail", {"account_ref": slot})["account"]["last_active_time"] == beat_at

            # Live grant while player is online -> PackNotice arrives on live TCP socket without kicking
            from realm_mail import warehouse_weapons
            weapon_id = min(warehouse_weapons())
            grant_res = call_admin(
                "accounts.items.mutate",
                {
                    "account_ref": slot,
                    "action": "grant",
                    "items": [{"item": 101, "quantity": 7777}, {"item": weapon_id, "quantity": 1}],
                },
            )
            assert grant_res["delivered_live"] is True and grant_res["kicked_online"] is False
            pack = next_msg(sock, MsgId.PackNotice, pb.PackNotice)
            assert any(i.main_item.item_id == 101 for i in pack.items)
            assert any(i.main_item.item_id == weapon_id for i in pack.items)

            det2 = call_admin("accounts.detail", {"account_ref": slot})
            gold = next(c["count"] for c in det2["currencies"] if c["item_id"] == 101)
            assert gold >= 7777
            w_inst = next(i for i in det2["instance_items"] if i["item_id"] == weapon_id)

            # Set stackable item count -> kicks online session cleanly and sets exact count
            set_res = call_admin(
                "accounts.items.mutate",
                {"account_ref": slot, "action": "set_count", "item_id": 101, "count": 12345},
            )
            assert set_res["kicked_online"] is True
            sock.close()
            sock = None

            det3 = call_admin("accounts.detail", {"account_ref": slot})
            assert det3["account"]["is_online"] is False
            assert det3["account"]["last_active_time"] >= beat_at
            # The previously unmaintained players.last_login_time stays at this sentinel in older saves.
            from realm_telemetry import UNRECORDED_LOGIN
            with game.lock, db.conn:
                db.conn.execute("UPDATE players SET last_login_time=? WHERE player_id=?", (UNRECORDED_LOGIN, pid))
                db.conn.execute("UPDATE referral_presence SET last_seen=? WHERE player=?", (first_seen, pid))
            legacy = call_admin("accounts.list", {"query": "bili_tester"})["accounts"][0]
            assert legacy["is_online"] is False and legacy["last_active_time"] == first_seen
            assert call_admin("accounts.detail", {"account_ref": slot})["account"]["last_active_time"] == first_seen
            assert next(c["count"] for c in det3["currencies"] if c["item_id"] == 101) == 12345

            # Remove stackable item & remove weapon instance
            call_admin("accounts.items.mutate", {"account_ref": slot, "action": "remove_item", "item_id": 101})
            call_admin(
                "accounts.items.mutate",
                {"account_ref": slot, "action": "remove_instance", "instance_id": w_inst["instance_id"]},
            )
            det4 = call_admin("accounts.detail", {"account_ref": slot})
            assert next(c["count"] for c in det4["currencies"] if c["item_id"] == 101) == 0
            assert all(i["instance_id"] != w_inst["instance_id"] for i in det4["instance_items"])

            # Profile update: duplicate name rejected, valid rename + level update accepted
            try:
                call_admin("accounts.profile.update", {"account_ref": slot, "nickname": "重名占用者"})
            except ValueError as err:
                assert "占用" in str(err) or "使用" in str(err)
            else:
                raise AssertionError("Duplicate nickname should be rejected")

            prof = call_admin("accounts.profile.update", {"account_ref": slot, "nickname": "新樱庭队长", "level": 45, "world_level": 3})
            assert prof["account"]["nickname"] == "新樱庭队长"
            assert prof["account"]["level"] == 45 and prof["account"]["world_level"] == 3
            lowered = call_admin("accounts.profile.update", {"account_ref": slot, "world_level": 0})
            assert lowered["account"]["world_level"] == 0
            with game.lock:
                from private_world_levels import state as world_levels
                assert world_levels(pid)[1:] == (0, 3)
            try:
                call_admin("accounts.profile.update", {"account_ref": slot, "world_level": 6})
            except ValueError:
                pass
            else:
                raise AssertionError("World level 6 must not be selectable in the console")

            # Reconnect player online, grant GM, then delete account while player is ONLINE!
            call_admin("gm.grant", {"username": "bili_tester"})
            with identity._write() as idb:
                login_ticket = realm_accounts.ticket(identity, idb, slot, "新樱庭队长")
            sock2, _, _ = login(game.port, login_ticket["ticket"])
            join(sock2)
            assert call_admin("accounts.detail", {"account_ref": slot})["account"]["is_online"] is True

            # Wrong confirmation rejected
            try:
                call_admin("accounts.delete", {"username": "bili_tester", "account_ref": slot, "confirm_username": "wrong"})
            except ValueError as err:
                assert "不一致" in str(err)
            else:
                raise AssertionError("Mismatched confirm_username must fail")

            del_res = call_admin(
                "accounts.delete",
                {"username": "bili_tester", "account_ref": slot, "confirm_username": "BILI_TESTER"},
            )
            assert del_res["deleted"] is True and del_res["kicked_online"] is True
            sock2.close()

            # Verify zero remaining records in identity.sqlite3 and game.sqlite, and both username & nickname freed!
            with closing(sqlite3.connect(state / "identity.sqlite3")) as idb:
                assert idb.execute("SELECT COUNT(*) FROM realm_accounts WHERE slot=?", (slot,)).fetchone()[0] == 0
                assert idb.execute("SELECT COUNT(*) FROM profiles WHERE slot=?", (slot,)).fetchone()[0] == 0
            with closing(sqlite3.connect(state / "game.sqlite")) as gdb:
                assert gdb.execute("SELECT COUNT(*) FROM private_slots WHERE slot=?", (slot,)).fetchone()[0] == 0
                assert gdb.execute("SELECT COUNT(*) FROM gm_grants WHERE slot=?", (slot,)).fetchone()[0] == 0

            recreated = realm_accounts.register(
                identity,
                {"username": "bili_tester", "password": "brand-new-password", "nickname": "新樱庭队长"},
                bind=False,
            )
            assert recreated["created"] is True and recreated["slot"] != slot
        finally:
            if sock is not None:
                sock.close()
            game.stop()

    print("PASS account activity timestamps, legacy presence, live/offline account detail, inventory, profile, kick and deletion")


if __name__ == "__main__":
    main()
