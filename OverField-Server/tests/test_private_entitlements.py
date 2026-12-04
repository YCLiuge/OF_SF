"""Actual player bootstrap, legacy migration, idempotence, concurrent grants and archive restore."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from migrate import backup, restore
from private_entitlements import (
    APPEARANCE_VERSION, CHAT_VERSION, CURRENCY_IDS, FURNITURE_COPIES, INITIAL_BALANCE, PHONE_VERSION, VERSION, grant,
)
from private_character_appearance import TOOLS
from utils.res_loader import res
from test_game_realm import login
from test_observed_initialization import call


def item(conn,player,key):
    row=conn.execute("SELECT item_detail_blob FROM items WHERE player_id=? AND item_id=?",(player,key)).fetchone()
    return pb.ItemDetail.FromString(row[0]) if row else None


def set_amount(conn,player,key,n):
    data=item(conn,player,key)
    data.main_item.base_item.num=n
    conn.execute("UPDATE items SET item_detail_blob=? WHERE player_id=? AND item_id=?",(data.SerializeToString(),player,key))


def achievement(conn, player, key):
    row = conn.execute("SELECT achieve_blob FROM achieve WHERE player_id=? AND achieve_id=?",
                       (player, key)).fetchone()
    return pb.Achieve.FromString(row[0]) if row else None


def run(directory,resources):
    state=directory/"state"
    state.mkdir()
    identity=LocalIdentity(state/"identity.sqlite3")
    slots=[identity.create_profile(name) for name in ("收藏甲","收藏乙")]
    game=LocalGameService(identity,state,resources,port=0)
    database=state/"game.sqlite"
    game.start()
    try:
        definitions=game.entitlements
        assert {101,102,109,104,107,108,110,126}<=set(CURRENCY_IDS)
        assert not {1,10,11,115,116,6001,6002,6003,6004,6005,62101} & set(CURRENCY_IDS)
        assert len(definitions.furniture)==732 and len(definitions.emoji)==314
        assert 5046021 in definitions.furniture and 5046031 not in definitions.furniture
        assert len(definitions.phone_items)==167
        tags = {tag: 0 for tag in (pb.EBagItemTag_Badge, pb.EBagItemTag_Umbrella, pb.EBagItemTag_Pendant, pb.EBagItemTag_AvatarFrame)}
        for raw in definitions.appearance_items.values():
            tags[pb.ItemDetail.FromString(raw).main_item.item_tag] += 1
        assert list(tags.values()) == [220, 147, 36, 54]
        assert len(definitions.appearance_tools) == 60
        assert {res.index("Weapon", "weapon")[key]["new_weapon_type"] for key in definitions.appearance_tools} == set(TOOLS.values())
        assert {7000,7019,8000,8203,8320} <= set(definitions.phone_items)
        assert not {7020,8055,8058,8200,8305} & set(definitions.phone_items)
        no_sprite={612031,612032,612033,612034,622027,622028,641027,641028}
        assert no_sprite <= definitions.emoji and no_sprite <= set(definitions.items)
        emotes = res.index("Chat", "chat_emotion")
        available_emotes = definitions.emoji - no_sprite
        other = {key for key in available_emotes if emotes[key].get("new_emotion_type") == 2}
        assert len(available_emotes) == 306 and len(other) == 106
        assert set(definitions.emoji_requirements) == {
            emotes[key]["achieve_condition_i_d"] for key in available_emotes if emotes[key].get("achieve_condition_i_d")
        }
        other_unlock = emotes[611045]["achieve_condition_i_d"]
        other_item = res.index("Achieve", "achieve")[other_unlock]["param"][0]
        assert other_item in definitions.emoji_items
        assert 632045 in other and 632045 not in definitions.emoji_items
        absent_item = 622027
        absent_unlock = emotes[absent_item]["achieve_condition_i_d"]
        assert absent_item not in definitions.emoji_items and absent_unlock not in definitions.emoji_requirements
        assert 4300011 not in definitions.items and 4535 not in definitions.animations
        players=[]
        for s in slots:
            sock,_,pid=login(game.port,identity.issue_ticket(*s))
            players.append(pid)
            with sock:
                sock.sendall(encode(MsgId.PlayerMainDataReq,pb.PlayerMainDataReq().SerializeToString(),3))
                bag=set()
                unlocked=None
                chat_achievements = {}
                for _ in range(130):
                    head,raw=receive(sock)
                    if head.msg_id==MsgId.PackNotice:
                        bag.update(i.main_item.item_id for i in pb.PackNotice.FromString(raw).items)
                    elif head.msg_id==MsgId.AchieveActionUnLockNotice:
                        unlocked=set(pb.AchieveActionUnLockNotice.FromString(raw).action_id_lst)
                    elif head.msg_id==MsgId.AchieveNotice:
                        chat_achievements.update((entry.achieve_id, entry.count)
                                                 for entry in pb.AchieveNotice.FromString(raw).achieves)
                    elif head.msg_id==MsgId.ChatUnLockExpressionNotice:
                        assert set(pb.ChatUnLockExpressionNotice.FromString(raw).expression_id) == available_emotes
                        break
                else:raise AssertionError("Missing native unlock notices")
                assert unlocked==definitions.menu_actions and {1200,101200,10700}<=unlocked
                assert all(chat_achievements.get(key, 0) >= target for key, target in definitions.emoji_requirements.items())
                assert absent_unlock not in chat_achievements
                assert set(definitions.items) | set(definitions.phone_items) | set(definitions.appearance_items) | definitions.appearance_tools <= bag
                assert call(sock,"SendAction",action_id=101200).status==pb.StatusCode_OK
                assert call(sock,"PopEmoji",emoji_id=1000).status==pb.StatusCode_OK
                for emoji in no_sprite:
                    assert call(sock,"PopEmoji",emoji_id=emoji).status==pb.StatusCode_CFG_NOT_FOUND
                assert call(sock,"PopEmoji",emoji_id=0xffffffff).status!=pb.StatusCode_OK
                assert call(sock,"SendChatMsg",type=1,expression=632045).status==pb.StatusCode_OK
        assert players[0]!=players[1]
    finally:
        game.stop()
    a,b=players
    clothing=4011012
    furnished=5040001
    with closing(sqlite3.connect(database)) as conn,conn:
        for pid in (a,b):
            assert all(item(conn,pid,key).main_item.base_item.num==INITIAL_BALANCE for key in CURRENCY_IDS)
            assert item(conn,pid,10).main_item.base_item.num==150 and item(conn,pid,11).main_item.base_item.num==800
        for pid in players:
            characters = [pb.Character.FromString(blob) for (blob,) in conn.execute(
                "SELECT character_blob FROM characters WHERE player_id=?", (pid,))]
            assert all(item(conn,pid,key).main_item.base_item.num >= 1 for key in (104000001,104000002,104000003))
            assert len(characters) == 36 and all(r.star==0 and r.level==1 for r in characters)
            from hidden_characters import ROLES
            assert set(ROLES) <= {r.character_id for r in characters}
            assert all(len(r.character_skill_list) >= 3 and all(s.skill_id for s in r.character_skill_list[:3])
                       for r in characters if r.character_id in ROLES)
            weapons = [pb.ItemDetail.FromString(blob).main_item.weapon for (blob,) in conn.execute(
                "SELECT item_detail_blob FROM items_s WHERE player_id=?", (pid,))
                if pb.ItemDetail.FromString(blob).main_item.HasField("weapon")]
            templates = {w.weapon_id for w in weapons}
            assert len(templates) == 654 and len({w.instance_id for w in weapons}) == len(weapons)
            assert definitions.appearance_tools <= templates
            assert all(r.equipment_presets[0].weapon in {w.instance_id for w in weapons} for r in characters)
        set_amount(conn,a,101,7)
        # Older saves can already have the realm receipt without owning some native expressions.
        preserved_item = next(key for key in definitions.emoji_items if key != other_item)
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (a, CHAT_VERSION))
        conn.execute("DELETE FROM items WHERE player_id=? AND item_id IN (?, ?)", (a, other_item, absent_item))
        conn.execute("DELETE FROM achieve WHERE player_id=? AND achieve_id IN (?, ?)", (a, other_unlock, absent_unlock))
        set_amount(conn, a, preserved_item, 4)
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (a,PHONE_VERSION))
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key=?", (a,APPEARANCE_VERSION))
        conn.execute("DELETE FROM items WHERE player_id=? AND item_id IN (5001,4000)", (a,))
        for instance, raw in conn.execute("SELECT instance_id,item_detail_blob FROM items_s WHERE player_id=?", (a,)).fetchall():
            gear = pb.ItemDetail.FromString(raw).main_item
            if gear.HasField("weapon") and gear.weapon.weapon_id == 1006001:
                conn.execute("DELETE FROM items_s WHERE player_id=? AND instance_id=?", (a, instance))
        conn.execute("INSERT INTO player_kv VALUES(?,'fishing_rod_wear','1006001',17)", (a,))
        conn.execute("DELETE FROM items WHERE player_id=? AND item_id=7001", (a,))
        set_amount(conn,a,8001,0)
        set_amount(conn,a,8002,9)
        # Simulate a pre-upgrade player with currency above the grant, purchased colors,
        # a real home placement and old progression. They never reconnect during migration.
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND system='private_entitlements'",(b,))
        set_amount(conn,b,102,2_500_000)
        set_amount(conn,b,10,43)
        set_amount(conn,b,5040002,16_543)
        conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?",(b,furnished))
        obj=pb.FurnitureDetailsInfo(furniture_id=17,furniture_item_id=furnished)
        conn.execute("INSERT INTO furnitures VALUES(?,?,?,?,?)",(9999,b,b,17,obj.SerializeToString()))
        outfit=item(conn,b,clothing)
        outfit.main_item.outfit.dye_schemes.add().is_un_lock=True
        raw_outfit=outfit.SerializeToString()
        conn.execute("UPDATE items SET item_detail_blob=? WHERE player_id=? AND item_id=?",(raw_outfit,b,clothing))
        conn.execute("UPDATE players SET level=23,exp=4711 WHERE player_id=?",(b,))
    game.start()
    try:
        with closing(sqlite3.connect(database)) as conn:
            assert item(conn,a,101).main_item.base_item.num==7
            assert item(conn, a, other_item).main_item.base_item.num == 1
            assert item(conn, a, preserved_item).main_item.base_item.num == 4
            assert achievement(conn, a, other_unlock).count == definitions.emoji_requirements[other_unlock]
            assert item(conn, a, absent_item) is None and achievement(conn, a, absent_unlock) is None
            assert conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND key=?",
                                (a, CHAT_VERSION)).fetchone()
            assert [item(conn,a,k).main_item.base_item.num for k in (7001,8001,8002)] == [1,1,9]
            assert [item(conn,a,k).main_item.base_item.num for k in (5001,4000)] == [1,1]
            rods = [pb.ItemDetail.FromString(raw).main_item.weapon
                    for raw, in conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=?", (a,))]
            expected_wear = res.index("Weapon", "weapon")[1006001]["durability"] - 17
            assert [w.durability for w in rods if w.weapon_id == 1006001] == [expected_wear]
            assert all(item(conn,b,k).main_item.base_item.num==INITIAL_BALANCE for k in CURRENCY_IDS)
            assert item(conn,b,10).main_item.base_item.num==43
            assert item(conn,b,clothing).SerializeToString()==raw_outfit
            assert item(conn,b,furnished).main_item.base_item.num==FURNITURE_COPIES-1
            assert item(conn,b,5040002).main_item.base_item.num==16_543
            assert conn.execute("SELECT level,exp FROM players WHERE player_id=?",(b,)).fetchone()==(23,4711)
    finally:game.stop()
    with closing(sqlite3.connect(database)) as conn,conn:
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND system='private_entitlements'",(a,))
        # A failure partway through a grant must not suppress the next valid attempt.
        conn.execute("CREATE TRIGGER fail_test BEFORE UPDATE ON items WHEN NEW.item_id=101 BEGIN SELECT RAISE(ABORT,'fixture'); END")
    with closing(sqlite3.connect(database)) as conn:
        try:
            with conn:grant(conn,a,definitions)
        except sqlite3.IntegrityError:pass
        else:raise AssertionError("Expected a transactional failure")
        assert item(conn,a,101).main_item.base_item.num==7
        assert not conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND key=?",(a,VERSION)).fetchone()
        with conn:conn.execute("DROP TRIGGER fail_test")
    barrier=Barrier(2)
    def claim(_):
        with closing(sqlite3.connect(database)) as conn,conn:
            barrier.wait(timeout=10)
            return grant(conn,a,definitions)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim,(0,1)))==[False,True]
    with closing(sqlite3.connect(database)) as conn,conn:
        set_amount(conn,a,101,900_001)
    archive=directory/"realm.zip"
    backup(state,archive)
    restored=directory/"restored"
    restore(archive,restored)
    with closing(sqlite3.connect(restored/"game.sqlite")) as conn,conn:
        assert not grant(conn,a,definitions) and not grant(conn,b,definitions)
        assert item(conn,a,101).main_item.base_item.num==900_001
        assert item(conn,b,clothing).SerializeToString()==raw_outfit
    print("PASS native balances, cosmetics, action/chat/emoji notices, offline migration, retained dye/placements, rollback, concurrent grants and backup restore.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as temp:
        run(Path(temp),parser.parse_args().resources)
