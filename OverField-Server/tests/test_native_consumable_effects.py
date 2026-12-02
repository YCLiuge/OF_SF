"""Exercise the retail consumable, player buff, scene and wardrobe operations together."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_consumables import FOOD, GLOBAL
from private_entitlements import WARDROBE_VERSION
from test_game_realm import login, join_after_intro
from test_native_events import rpc
from utils import db
from utils.pb_create import make_item


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    accounts = [identity.create_profile(name) for name in ("料理甲", "料理乙")]
    game = LocalGameService(identity, root, resources, port=0)
    notices = {getattr(MsgId, key): getattr(pb, key) for key in
               ("PackNotice", "PlayerBuffNotice", "OutfitPresetUpdateNotice", "ServerSceneSyncDataNotice")}

    def enter(index):
        sock, _, pid = login(game.port, identity.issue_ticket(*accounts[index]))
        main, scene = join_after_intro(sock)
        return sock, pid, main, scene

    def request(sock, op, seq, **fields):
        return rpc(sock, op, seq, notices=notices, **fields)

    def take(sock, seq, item, num=1):
        reply, updates = request(sock, "ItemUse", seq, item_id=item, num=num)
        assert reply.status == pb.StatusCode_OK, (item, reply.status)
        return updates

    def effects(notice):
        return {(group.system_type, buff.buff_id): buff.end_time for group in notice.player_buffs
                for buff in group.buff_lst}

    def buff_delta(frames):
        return {entry: end for msg in frames if isinstance(msg, pb.PlayerBuffNotice)
                for entry, end in effects(msg).items()}

    def equip(sock, seq, char, hair, clothes):
        return request(sock, "OutfitPresetUpdate", seq, char_id=char,
                       preset=pb.OutfitPreset(hair=hair, clothes=clothes))[0].status

    base = 1800000000
    with patch("private_consumables.time") as clock:
        clock.time.return_value = base
        game.start()
        try:
            owner, pid, main, scene = enter(0)
            peer, peer_id, _, _ = enter(1)
            with owner, peer:
                assert not effects(main) and not scene.data.players[0].food_buff_ids
                assert not scene.data.players[0].global_buff_ids
                with game.lock, db.conn:
                    for key, quantity in ((5013001, 3), (5013002, 1), (5013005, 1), (482, 1), (491, 1)):
                        db.set_item_detail(pid, make_item(key, quantity, pid).SerializeToString(), key)
                    for key in (5013000, 5013010):
                        db.set_item_detail(peer_id, make_item(key, 1, peer_id).SerializeToString(), key)
                assert buff_delta(take(peer, 40, 5013000)) == {(FOOD, 5013000): base + 60}
                assert buff_delta(take(peer, 41, 5013010))[(FOOD, 5013010)] == base + 900
                assert equip(owner, 11, 103002, 4011012, 4200013) != pb.StatusCode_OK
                assert equip(owner, 12, 101001, 4013022, 4100013) != pb.StatusCode_OK
                assert buff_delta(take(owner, 13, 5013001, 2)) == {(FOOD, 5013001): base + 1800}
                assert not buff_delta(take(owner, 13, 5013001, 2))
                assert request(owner, "ItemUse", 14, item_id=5013001, num=2)[0].status == pb.StatusCode_ITEM_NOT_ENOUGH
                assert buff_delta(take(owner, 15, 5013002)) == {(FOOD, 5013002): base + 900}
                assert buff_delta(take(owner, 16, 5013005)) == {(FOOD, 5013001): 0, (FOOD, 5013005): base + 900}
                assert buff_delta(take(owner, 17, 482)) == {(GLOBAL, 481): base + 3 * 86400}
                assert equip(owner, 18, 103002, 4011012, 4200013) == pb.StatusCode_OK
                assert equip(owner, 19, 101001, 4013022, 4100013) != pb.StatusCode_OK
                assert buff_delta(take(owner, 20, 491)) == {(GLOBAL, 491): base + 86400}
                assert equip(owner, 21, 101001, 4013022, 4100013) == pb.StatusCode_OK
                assert equip(owner, 22, 101001, 4011022, 4011013) != pb.StatusCode_OK
                _, seen = request(peer, "PlayerPing", 23)
                assert any(action.action_type == pb.SceneActionType_ADD_GOLBAL_BUFF and list(action.player.global_buff_ids) == [491]
                           for msg in seen if isinstance(msg, pb.ServerSceneSyncDataNotice)
                           for entry in msg.data if entry.player_id == pid for action in entry.server_data)
                # Simulate a previously marked role with missing clothing and a stack-only legacy outfit.
                with game.lock, db.conn:
                    db.conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (pid, WARDROBE_VERSION))
                    db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=4200013", (pid,))
                    old = pb.ItemDetail()
                    old.main_item.item_id = old.main_item.base_item.item_id = 4100013
                    old.main_item.base_item.num = 1
                    old.main_item.item_tag = pb.EBagItemTag_Fashion
                    db.set_item_detail(pid, old.SerializeToString(), 4100013)
        finally:
            game.stop()
        game.start()
        try:
            owner, _, main, scene = enter(0)
            peer, _, _, _ = enter(1)
            with owner, peer:
                assert effects(main) == {(FOOD, 5013002): base + 900, (FOOD, 5013005): base + 900,
                                         (GLOBAL, 481): base + 3 * 86400, (GLOBAL, 491): base + 86400}
                me = next(p for p in scene.data.players if p.player_id == pid)
                assert set(me.food_buff_ids) == {5013002, 5013005} and set(me.global_buff_ids) == {481, 491}
                with game.lock:
                    assert len(game.entitlements.fashion) == 542
                    for key in game.entitlements.fashion:
                        outfit = pb.ItemDetail.FromString(db.get_item_detail(pid, key)).main_item.outfit
                        assert outfit.outfit_id == key and outfit.dye_schemes[0].is_un_lock
                assert request(owner, "UpdateTeam", 60, char1=103002)[0].status == pb.StatusCode_OK
                dungeon, _ = request(owner, "DungeonEnter", 61, dungeon_id=11101, char1=101001)
                assert dungeon.status == pb.StatusCode_OK and dungeon.team.char1.char_id == 101001
                assert request(owner, "CharacterDead", 62, character_id=101001)[0].status == pb.StatusCode_OK
                request(peer, "GetWeapon", 64)
                clock.time.return_value = base + 86400
                request(owner, "PlayerPing", 25)
                _, updates = request(owner, "PlayerPing", 26)
                assert buff_delta(updates) == {(FOOD, 5013002): 0, (FOOD, 5013005): 0, (GLOBAL, 491): 0}
                cleaned = next(msg for msg in updates if isinstance(msg, pb.OutfitPresetUpdateNotice))
                role, = cleaned.chars
                assert role.character_id == 101001 and role.outfit_presets[0].hair == 4011012
                assert role.outfit_presets[0].clothes == 4011013
                visible, = [action.player for msg in updates if isinstance(msg, pb.ServerSceneSyncDataNotice)
                            for entry in msg.data for action in entry.server_data
                            if action.action_type == pb.SceneActionType_UPDATE_FASHION]
                assert visible.team.char1.char_id == 101001 and visible.team.char1.is_dead
                assert visible.team.char1.outfit_preset.clothes == 4011013 and not visible.team.char2.char_id
                assert list(visible.global_buff_ids) == [481] and not visible.food_buff_ids
                _, remote = request(peer, "GetWeapon", 65)
                assert not any(entry.player_id == pid for msg in remote if isinstance(msg, pb.ServerSceneSyncDataNotice)
                               for entry in msg.data)
                assert equip(owner, 27, 101001, 4013022, 4100013) != pb.StatusCode_OK
                assert equip(owner, 28, 103002, 4011012, 4200013) == pb.StatusCode_OK
                assert request(owner, "DungeonExit", 63)[0].status == pb.StatusCode_OK
        finally:
            game.stop()
        clock.time.return_value = base + 4 * 86400
        game.start()
        try:
            owner, _, main, _ = enter(0)
            with owner:
                role = next(char for char in main.characters if char.character_id == 103002)
                assert role.outfit_presets[0].hair == 4013022 and role.outfit_presets[0].clothes == 4013023
                assert not effects(main)
        finally:
            game.stop()
    print("PASS native food effects, bidirectional wardrobe potions, online/offline expiry, replay, scene and 542 outfits.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().resources)
