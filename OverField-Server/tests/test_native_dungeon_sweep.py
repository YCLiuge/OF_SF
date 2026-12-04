"""Exercise material, coin and equipment sweeps through the national PC packet dispatcher."""
import argparse
from itertools import count
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login
from test_native_gacha import call
from utils import db
from utils.pb_create import make_item
from private_dungeon_sweep import drop_plan
from private_dungeons import _table, load, save, scene
from private_first_quest import saved
from private_inventory import capacity, replace_slots, slots
from private_arcade_wallet import wallet


def stacked(items):
    return {i.main_item.item_id: i.main_item.base_item.num for i in items if i.main_item.HasField("base_item")}


def manual_dungeons(host, sock, player):
    sequence = count(140)

    def request(name, **fields):
        return call(sock, name, next(sequence), **fields)

    coin = 120201
    kind = pb.TreasureBoxLocType_DUNGEON

    def set_multiple(stage, amount):
        return request("GenericGameA", generic_msg_id=2,
                       params=[{"int_value": stage}, {"int_value": amount}])

    def enter(stage):
        return request("DungeonEnter", dungeon_id=stage, char1=101001)

    def preview():
        return request("TreasureBoxOpen", treasure_box_index=0, loc_type=kind)

    def take(index=-1, packet=None):
        return call(sock,"TreasureBoxPickup", next(sequence) if packet is None else packet,
                    box_index=0, loc_type=kind, pick_index=index)

    def stock(item, total):
        db.set_item_detail(player, make_item(item,total,player).SerializeToString(), item)

    with host.lock, db.conn:
        stock(10, 0)
    assert set_multiple(coin,2).status == pb.StatusCode_OK
    started = enter(coin)
    assert started.status == pb.StatusCode_OK and started.treasure_boxes[0].state == pb.TreasureBoxState_Close
    assert request("DungeonFinish").status == pb.StatusCode_OK
    rolled = preview()
    assert rolled.status == pb.StatusCode_OK and stacked(rolled.items) == {1:600,101:2400}
    assert enter(coin).treasure_boxes[0].state == pb.TreasureBoxState_Open
    assert set_multiple(coin,3).status == pb.StatusCode_OK and preview() == rolled
    assert take().status == pb.StatusCode_ITEM_NOT_ENOUGH
    assert preview() == rolled
    with host.lock, db.conn:
        stock(10, 150)
        before = wallet(player, 101)
    receipt = next(sequence)
    first = take(0, packet=receipt)
    assert first.status == pb.StatusCode_OK and stacked(first.items) == {1:600}
    assert take(0, packet=receipt) == first
    with host.lock:
        assert wallet(player, 10) == 90 and wallet(player, 101) == before
    # A transaction paid once retains any remaining reward across a new visit.
    retried = request("DungeonRepeatEnter", char1=101001)
    assert retried.status == pb.StatusCode_OK and retried.treasure_boxes[0].state == pb.TreasureBoxState_Open
    assert stacked(preview().items) == {101:2400}
    assert stacked(take().items) == {101:2400}
    with host.lock:
        assert wallet(player, 10) == 90 and wallet(player, 101) == before + 2400
    assert request("DungeonRepeatEnter", char1=101001).treasure_boxes[0].state == pb.TreasureBoxState_Close
    assert stacked(preview().items) == {1:900,101:3600}
    assert stacked(take().items) == {1:900,101:3600}
    with host.lock:
        assert wallet(player, 10) == 0 and wallet(player, 101) == before + 6000
    assert request("DungeonExit").status == pb.StatusCode_OK

    # Pre-fix saves may have already shown a reward without taking payment.
    # Keep that reward once and use authored rewards on the next visit.
    with host.lock, db.conn:
        old = pb.TreasureBoxData(index=0, box_id=3120201, state=pb.TreasureBoxState_Open)
        old.rewards.append(make_item(101,10,player))
        db.conn.execute("INSERT OR REPLACE INTO private_boxes(player_id,zone,dynamic,idx,template,data) "
                        "VALUES(?,?,0,0,?,?)", (player,-coin,3120201,old.SerializeToString()))
    assert enter(coin).treasure_boxes[0].state == pb.TreasureBoxState_Open
    assert stacked(preview().items) == {101:10}
    assert stacked(take().items) == {101:10}
    assert request("DungeonRepeatEnter", char1=101001).treasure_boxes[0].state == pb.TreasureBoxState_Close
    assert stacked(preview().items) == {1:900,101:3600}
    assert request("DungeonExit").status == pb.StatusCode_OK

    armor = 220201
    with host.lock, db.conn:
        stock(10, 60)
        full = {}
        for slot in range(1,capacity(player)+1):
            gear=make_item(1102205,1,player,equipment_level=20)
            gear.pack_type = pb.ItemDetail.PackType_TempPack
            gear.main_item.temp_pack_index = slot
            full[slot] = gear
        replace_slots(player, full)
        gear_level = _table("Dungeon","dungeon")[armor]["monster_lv"]
    assert enter(armor).status == pb.StatusCode_OK
    assert request("DungeonFinish").status == pb.StatusCode_OK
    rolled = preview()
    gear = next(i.main_item.armor for i in rolled.items if i.main_item.HasField("armor"))
    assert gear.level == gear_level
    assert take().status == pb.StatusCode_Temp_Pack_Is_Full
    assert preview() == rolled
    with host.lock, db.conn:
        assert wallet(player, 10) == 60 and len(slots(player)) == len(full)
        replace_slots(player,{})
    assert take().status == pb.StatusCode_OK
    with host.lock:
        assert wallet(player, 10) == 30
        held = {i.main_item.armor.instance_id for i in slots(player).values() if i.main_item.HasField("armor")}
        assert gear.instance_id in held
    assert request("DungeonExit").status == pb.StatusCode_OK

    # Authored kills count once per visit, and an off-template report grants no progress.
    stage = 11101
    with host.lock:
        point = next(x for x in scene(stage)["MonsterInfos"] if x.get("Index",0))
        args = {"monster_index":point["Index"], "monster_id":point["UnitID"]}
        def progress():
            return saved(player,500101).conditions[0].progress
        assert progress() == 0
    assert enter(stage).status == pb.StatusCode_OK
    assert request("MonsterDead", monster_index=point["Index"], monster_id=1).status == pb.StatusCode_OK
    assert request("MonsterDead", **args).status == pb.StatusCode_OK
    assert request("MonsterDead", **args).status == pb.StatusCode_OK
    with host.lock:
        assert progress() == 1
    assert request("DungeonRepeatEnter", char1=101001).status == pb.StatusCode_OK
    assert request("MonsterDead", **args).status == pb.StatusCode_OK
    with host.lock:
        assert progress() == 2
    assert request("DungeonExit").status == pb.StatusCode_OK


def world_level_drops(host, sock, player):
    sequence = count(230)
    stages = 220106, 220206
    ok = pb.StatusCode_OK
    loc = pb.TreasureBoxLocType_DUNGEON

    def request(name, **fields):
        return call(sock, name, next(sequence), **fields)

    def equipment(items):
        return [getattr(i.main_item, kind) for i in items
                if (kind := i.main_item.WhichOneof("item")) in ("weapon", "armor")]

    with host.lock, db.conn:
        db.conn.execute("INSERT INTO player_kv VALUES(?, 'world_level', 'highest', 5)", (player,))
        db.set_item_detail(player, make_item(10, 180, player).SerializeToString(), 10)
        for stage in stages:
            previous = load(player, _table("Dungeon", "dungeon")[stage]["dungeon_i_d"])
            previous.finish_times = 1
            save(player, previous)

    assert request("ChangeWorldLevel", world_level=5).status == ok
    all_levels = set()
    with patch("private_dungeon_sweep.random", Random(2)):
        for stage, kind in zip(stages, ("weapon", "armor")):
            receipt = next(sequence)
            swept = call(sock, "DungeonSweep", receipt, dungeon_id=stage)
            assert swept.status == ok
            assert call(sock, "DungeonSweep", receipt, dungeon_id=stage) == swept
            assert len(equipment(swept.rewards)) == 6
            for detail in swept.rewards:
                if detail.main_item.HasField(kind):
                    stats = getattr(detail.main_item, kind)
                    all_levels.add(stats.level)
                    assert 90 <= stats.level <= 100
                    table = _table(kind.capitalize(), kind)
                    rule = table[detail.main_item.item_id]
                    groups = _table(kind.capitalize(), f"{kind}_property")[rule[f"{kind}_property_i_d"]]
                    group = groups[f"{kind}_property_group_info"][stats.property_index - 1]
                    assert group["min_level"] <= stats.level <= group["max_level"]
                    with host.lock:
                        assert pb.ItemDetail.FromString(db.get_item_detail(player, instance_id=stats.instance_id)) == detail
        assert max(all_levels) == 100 and min(all_levels) <= 95

        assert request("DungeonEnter", dungeon_id=stages[1], char1=101001).status == ok
        assert request("DungeonFinish").status == ok
        preview = request("TreasureBoxOpen", treasure_box_index=0, loc_type=loc)
        shown = equipment(preview.items)
        assert preview.status == ok and len(shown) == 6
        assert all(90 <= item.level <= 100 for item in shown)

        # A tier change only applies to unrolled rewards.
        assert request("ChangeWorldLevel", world_level=1).status == ok
        assert request("TreasureBoxOpen", treasure_box_index=0, loc_type=loc) == preview
        receipt = next(sequence)
        taken = call(sock, "TreasureBoxPickup", receipt, box_index=0, loc_type=loc, pick_index=-1)
        assert taken.status == ok and equipment(taken.items) == shown
        assert call(sock, "TreasureBoxPickup", receipt, box_index=0, loc_type=loc, pick_index=-1) == taken
        assert request("DungeonExit").status == ok
        lower = request("DungeonSweep", dungeon_id=stages[1])
        assert lower.status == ok and len(equipment(lower.rewards)) == 6
        assert all(39 <= item.level <= 49 for item in equipment(lower.rewards))
    with host.lock:
        assert wallet(player, 10) == 60


def run(root, resources):
    users = LocalIdentity(root/"identity.sqlite3")
    profile = users.create_profile("扫荡测试")
    host = LocalGameService(users, root, resources, port=0)
    def connect():
        sock, _, pid = login(host.port, users.issue_ticket(*profile))
        join_after_intro(sock)
        return sock,pid
    def vitality(pid, value):
        db.set_item_detail(pid, make_item(10,value,pid).SerializeToString(),10)
    def qty(response):
        return {i.main_item.item_id:i.main_item.base_item.num for i in response.rewards if i.main_item.HasField("base_item")}
    host.start()
    try:
        sock,pid = connect()
        with sock:
            with host.lock, db.conn:
                configs = [r for r in _table("Dungeon","dungeon").values() if r.get("is_can_sweep")]
                assert len(configs)==152
                for row in configs:
                    stacks,pool,count = drop_plan(row)
                    assert count and 1 in stacks and (len(stacks)>1 or pool), row["i_d"]
                    for template in pool:
                        kind = "Weapon" if _table("Weapon","weapon").get(template) else "Armor"
                        info = _table(kind,kind.lower())[template]
                        prop = _table(kind,kind.lower()+"_property")[info[kind.lower()+"_property_i_d"]]
                        assert any(g["min_level"]<=row["monster_lv"]<=g["max_level"] for g in prop[kind.lower()+"_property_group_info"]), (row["i_d"],template)
                vitality(pid, 150)
                old_gold = wallet(pid,101)
            assert call(sock,"DungeonSweep",34,dungeon_id=120202).status==pb.StatusCode_DungeonUnlock
            gold = call(sock,"DungeonSweep",35,dungeon_id=120201)
            assert gold.status==pb.StatusCode_OK and qty(gold)=={1:300,101:1200}
            assert call(sock,"DungeonSweep",35,dungeon_id=120201)==gold
            with host.lock:
                assert wallet(pid,101)==old_gold+1200 and wallet(pid,10)==120 and load(pid,120201).finish_times==1
            pref = [{"int_value":120101}, {"int_value":2}]
            assert call(sock,"GenericGameA",36,generic_msg_id=2,params=pref).status==pb.StatusCode_OK
            pref[1]["int_value"]=4
            assert call(sock,"GenericGameB",37,generic_msg_id=2,params=pref).status==pb.StatusCode_BAD_REQ
            book = call(sock,"DungeonSweep",38,dungeon_id=120101)
            assert book.status==pb.StatusCode_OK and qty(book)=={1:600,191:2}
            with host.lock, db.conn:
                db.conn.execute("UPDATE players SET level=50 WHERE player_id=?",(pid,))
            armor = call(sock,"DungeonSweep",39,dungeon_id=220201)
            assert armor.status==pb.StatusCode_OK,armor.status
            gear = next(i.main_item.armor for i in armor.rewards if i.main_item.HasField("armor"))
            assert gear.instance_id and gear.level==_table("Dungeon","dungeon")[220201]["monster_lv"]
            with host.lock,db.conn:
                vitality(pid,0)
                assert db.get_item_detail(pid,instance_id=gear.instance_id)
            assert call(sock,"DungeonSweep",40,dungeon_id=120101).status==pb.StatusCode_ITEM_NOT_ENOUGH
            with host.lock:
                assert wallet(pid,10)==0 and load(pid,120101).finish_times==1
            manual_dungeons(host, sock, pid)
            world_level_drops(host, sock, pid)
        host.stop()
        host.start()
        sock,same=connect()
        with sock:
            query = call(sock,"GenericGameB",48,generic_msg_id=2,params=[{"int_value":120101}])
            assert query.status==pb.StatusCode_OK and [p.int_value for p in query.params]==[120101,2]
            with host.lock:
                assert same==pid and db.get_item_detail(pid,instance_id=gear.instance_id)
    finally:
        host.stop()
    print("PASS 152 sweep plans, manual and swept rewards, fixed multiplier and cost, partial replay, full bag, legacy chest, per-visit kills, and World 1/5 gear ranges.")


if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--resources",required=True,type=Path)
    with TemporaryDirectory() as tmp:
        run(Path(tmp),args.parse_args().resources)
