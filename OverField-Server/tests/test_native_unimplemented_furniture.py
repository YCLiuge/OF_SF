"""Exercise legacy and current furniture states through real native requests."""
import argparse
from pathlib import Path

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_entitlements import FURNITURE_COPIES
from test_game_realm import join, login, next_msg, temporary_realm
from test_native_gacha import call
from utils import db
from utils.pb_create import make_item

MISSING_TROPHY = 5046031
AVAILABLE_TROPHY = 5046021
OLD_PLACEMENT = 900001
OLD_HAND = 900002


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    owner_profile = identity.create_profile("奖杯核验")
    guest_profile = identity.create_profile("家具访客")
    game = LocalGameService(identity, state, resources, port=0)
    ok, missing = pb.StatusCode_OK, pb.StatusCode_CFG_NOT_FOUND

    def connect(profile):
        sock, _, uid = login(game.port, identity.issue_ticket(*profile))
        main, _ = join(sock)
        return sock, uid, {entry.item_id: entry.num for entry in main.furniture_item_info}

    def visit(sock, channel):
        assert call(sock, "ChangeSceneChannel", 5, scene_id=9999, channel_label=channel).status == ok
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice).data.scene_garden_data

    def stock(player, template):
        with game.lock:
            raw = db.get_item_detail(player, item_id=template)
        return pb.ItemDetail.FromString(raw).main_item.base_item.num if raw else 0

    game.start()
    try:
        owner, uid, _ = connect(owner_profile)
        with owner:
            visit(owner, uid)
            assert stock(uid, MISSING_TROPHY) == 0
            assert stock(uid, AVAILABLE_TROPHY) == FURNITURE_COPIES
            with game.lock, db.conn:
                db.set_item_detail(uid, make_item(MISSING_TROPHY, 3, uid).SerializeToString(), MISSING_TROPHY)

            assert call(owner, "HandingFurniture", 10, item_id=MISSING_TROPHY).status == missing
            assert call(owner, "PlaceFurniture", 11, furniture_item_id=MISSING_TROPHY).status == missing
            assert stock(uid, MISSING_TROPHY) == 3

            hand = call(owner, "HandingFurniture", 12, item_id=AVAILABLE_TROPHY)
            assert hand.status == ok
            placed = call(owner, "PlaceFurniture", 13, furniture_id=hand.furniture_id,
                          furniture_item_id=AVAILABLE_TROPHY)
            assert placed.status == ok
            assert call(owner, "TakeOutFurniture", 14, furniture_id=hand.furniture_id).status == ok
            assert call(owner, "TakeOutHandingFurniture", 15, furniture_id=hand.furniture_id).status == ok
            assert stock(uid, AVAILABLE_TROPHY) == FURNITURE_COPIES

            valid = call(owner, "PlaceFurniture", 16, furniture_item_id=AVAILABLE_TROPHY)
            assert valid.status == ok
            valid_id = valid.furniture_details_info.furniture_id
            old = pb.FurnitureDetailsInfo(furniture_id=OLD_PLACEMENT, furniture_item_id=MISSING_TROPHY)
            scheme = pb.GardenFurnitureBatchUpdateNotice(new_furniture_list=[old])
            with game.lock, db.conn:
                db.set_furniture(9999, uid, uid, OLD_PLACEMENT, old.SerializeToString())
                db.conn.execute("INSERT INTO realm_garden_schemes(player,slot,layout) VALUES(?,?,?)",
                                (uid, 0, scheme.SerializeToString()))
            assert call(owner, "TakeOutFurniture", 17, furniture_id=OLD_PLACEMENT).status == missing
            assert call(owner, "GardenFurnitureApplyScheme", 18, scheme_id=0).status == missing
            assert stock(uid, MISSING_TROPHY) == 3
            assert stock(uid, AVAILABLE_TROPHY) == FURNITURE_COPIES - 1

        game.stop()
        game.start()
        with game.lock, db.conn:
            db.conn.execute("INSERT INTO realm_hand_furniture VALUES(?,?,?)", (uid, OLD_HAND, MISSING_TROPHY))
        guest, _, _ = connect(guest_profile)
        with guest:
            garden = visit(guest, uid)
            assert valid_id in garden.garden_furniture_info_map
            assert OLD_PLACEMENT not in garden.garden_furniture_info_map
            assert OLD_PLACEMENT not in garden.furniture_player_map
            assert stock(uid, MISSING_TROPHY) == 3

            owner, again, reserved = connect(owner_profile)
            with owner:
                assert again == uid and MISSING_TROPHY not in reserved
                assert reserved[AVAILABLE_TROPHY] == 1
                assert stock(uid, MISSING_TROPHY) == 5
                with game.lock:
                    assert not db.get_furniture(9999, uid, uid, OLD_PLACEMENT)
                    assert not db.conn.execute("SELECT 1 FROM realm_hand_furniture WHERE fid=?", (OLD_HAND,)).fetchone()

        game.stop()
        game.start()
        owner, again, _ = connect(owner_profile)
        with owner:
            assert again == uid and stock(uid, MISSING_TROPHY) == 5
            garden = visit(owner, uid)
            assert list(garden.garden_furniture_info_map) == [valid_id]
    finally:
        game.stop()
    print("PASS missing trophy: native blocks, visitor scene, exact-once refunds, and valid trophy handling.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with temporary_realm() as state:
        run(state, parser.parse_args().resources)
