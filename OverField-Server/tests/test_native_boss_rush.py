"""Real native Boss Rush sessions, battle restarts, best teams, scoped rankings and rewards."""
import argparse
from datetime import datetime
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService,pb
from local_identity import LocalIdentity
from private_dungeons import _table,reward_items
from private_shop import CN,balance
from test_game_realm import join,login
from test_observed_initialization import call
from utils import db
from utils.pb_create import make_item


def run(state,resources):
    identity=LocalIdentity(state/"identity.sqlite3")
    profiles=[identity.create_profile(n) for n in ("联合甲","联合乙","联合丙")]
    game=LocalGameService(identity,state,resources,port=0)
    clock=[int(datetime(2025,8,29,8,tzinfo=CN).timestamp())*1000]
    sid=1001; fields={"season_id":sid}; ok=pb.StatusCode_OK
    def connect(n):
        s,_,pid=login(game.port,identity.issue_ticket(*profiles[n]))
        join(s)
        return s,pid
    def count(pid,key):
        with game.lock:
            item=balance(pid,key)
            return item.main_item.base_item.num if item else 0
    def start(sock,index):return call(sock,"BossRushStartChallenge",stage_index=index,**fields)
    def enter(sock,*ids):return call(sock,"BossRushEnterStage",characters=ids,**fields)
    def battle(sock):return call(sock,"BossRushStartBattle",**fields)
    def leave(sock,n):return call(sock,"BossRushLeaveStage",total_damage_hp=n,**fields)
    def claim(sock):return call(sock,"BossRushQuestReward",achieve_id=18100101,**fields)
    def ranked(sock):return call(sock,"BossRushFriendRank",**fields)
    def detail(sock,pid):return call(sock,"BossRushFriendDetail",player_id=pid)
    def close_run(sock):return call(sock,"BossRushTerminateChallenge",**fields)
    with patch("private_boss_rush.now_ms",side_effect=lambda:clock[0]):
        game.start()
        try:
            a,owner=connect(0);b,friend=connect(1);c,stranger=connect(2)
            with a,b,c:
                available=count(owner,131)
                assert call(a,"BossRushInfo").info.season_id==sid
                assert start(a,1).status==pb.StatusCode_Activity_Close
                assert start(a,-1).status!=ok and start(a,100).status!=ok
                assert enter(a,101001).status!=ok and battle(a).status!=ok and leave(a,300000).status!=ok
                assert claim(a).status!=ok
                assert start(a,0).status==ok and start(a,0).status==ok and count(owner,131)==available-1
                assert enter(a).status!=ok and enter(a,101001,101001).status!=ok and enter(a,99999).status!=ok
                assert enter(a,101001).status==ok and enter(a,101001).status==ok
                begun=battle(a)
                assert begun.status==ok and begun.battle_start_time==clock[0] and battle(a)==begun
                assert call(a,"BossRushLeaveStage",battle_info=pb.BossRushStageBattleInfo(stage_index=8),**fields).status!=ok
                assert count(friend,131)==available and not ranked(b).rank_info
                assert detail(c,owner).status!=ok
        finally:game.stop()
        game.start()
        try:
            a,_=connect(0);b,_=connect(1);c,_=connect(2)
            with a,b,c:
                clock[0]+=2300
                assert battle(a).battle_start_time==begun.battle_start_time
                assert leave(a,160000).status==ok and leave(a,160000).status==ok
                assert leave(a,2).status!=ok
                live=call(a,"BossRushInfo",**fields).info
                stage=live.stage_infos[0]
                assert (stage.total_score,stage.total_damage_hp,stage.total_consume_time)==(160000,160000,2300)
                assert len(stage.teams)==1 and list(stage.teams[0].characters)==[101001]
                assert enter(a,101001).status==pb.StatusCode_CHARACTER_ENTER_BOSS_RUSH
                assert close_run(a).status==ok and close_run(a).status==ok
                settled=call(a,"BossRushInfo",**fields).info
                assert settled.best_total_score==160000 and settled.current_stage_index==-1
                assert not settled.stage_infos[0].teams and not settled.used_characters
                with game.lock:amounts=reward_items(owner,5050101)
                balances={i:count(owner,i) for i in amounts}
                assert claim(a).status==ok and {i:count(owner,i)-n for i,n in balances.items()}==amounts
                assert claim(a).status==pb.StatusCode_REPEAT_GET_REWARD and claim(b).status!=ok

                boxes, legacy_box = 6022010, 6022050
                initial_boxes = count(owner, boxes)
                assert amounts[boxes] == 2 and amounts[650] == 1
                alloy = count(owner, 650)
                alloy_use = call(a, "ItemUse", item_id=650, num=1)
                assert alloy > 0 and alloy_use.status == pb.StatusCode_BAD_REQ and not alloy_use.items
                assert count(owner, 650) == alloy
                with game.lock, db.conn:
                    db.set_players_info(owner, "level", 37)
                    legacy = make_item(legacy_box, 1, owner)
                    db.set_item_detail(owner, legacy.SerializeToString(), legacy_box)
                    authored_pool = _table("Reward", "reward_item_pool")[legacy_box]["reward_item_pool_group"]
                    item_rows = _table("Item", "item")
                    module_ids = {row["item_i_d"] for row in authored_pool}
                    assert len(module_ids) == 120
                    assert sum(item_rows[item_id]["quality"] == 4 for item_id in module_ids) == 60
                assert call(a, "ItemUse", item_id=boxes, num=2, choose_item_id=legacy_box).status == pb.StatusCode_BAD_REQ
                assert count(owner, boxes) == initial_boxes
                with patch("private_gifts.randbelow", side_effect=(0, 99, 0)):
                    opened = call(a, "ItemUse", item_id=boxes, num=2)
                    replay = call(a, "ItemUse", item_id=boxes, num=2)
                    opened_legacy = call(a, "ItemUse", item_id=legacy_box, num=1)
                assert opened.status == ok and opened == replay and opened_legacy.status == ok
                assert len(opened.items) == 2 and len(opened_legacy.items) == 1
                assert count(owner, boxes) == initial_boxes - 2 and count(owner, legacy_box) == 0
                assert {item_rows[item.main_item.item_id]["quality"] for item in opened.items} == {3, 4}
                instances = set()
                with game.lock:
                    for detail_row in (*opened.items, *opened_legacy.items):
                        main = detail_row.main_item
                        assert main.item_id in module_ids and main.WhichOneof("item") == "armor"
                        assert (main.armor.level, main.armor.property_index) == (37, 4)
                        instances.add(main.armor.instance_id)
                        assert pb.ItemDetail.FromString(db.get_item_detail(owner, instance_id=main.armor.instance_id)) == detail_row
                assert len(instances) == 3

                with game.lock, db.conn:
                    db.conn.execute("INSERT INTO player_kv VALUES(?, 'world_level', 'highest', 5)", (owner,))
                    for box_id in (boxes, legacy_box):
                        db.set_item_detail(owner, make_item(box_id, 24, owner).SerializeToString(), box_id)
                assert call(a, "ChangeWorldLevel", world_level=5).status == ok
                high_levels = set()
                rules = _table("Armor", "armor")
                curves = _table("Armor", "armor_property")
                with patch("private_ground_loot.random", Random(0)):
                    for box_id in (boxes, legacy_box):
                        reward = call(a, "ItemUse", item_id=box_id, num=24)
                        assert reward.status == ok and len(reward.items) == 24
                        assert call(a, "ItemUse", item_id=box_id, num=24) == reward
                        assert count(owner, box_id) == 0
                        with game.lock:
                            for item in reward.items:
                                main = item.main_item
                                assert main.item_id in module_ids and main.WhichOneof("item") == "armor"
                                high_levels.add(main.armor.level)
                                assert 90 <= main.armor.level <= 100
                                curve = curves[rules[main.item_id]["armor_property_i_d"]]["armor_property_group_info"]
                                group = curve[main.armor.property_index - 1]
                                assert group["min_level"] <= main.armor.level <= group["max_level"]
                                assert pb.ItemDetail.FromString(db.get_item_detail(owner, instance_id=main.armor.instance_id)) == item
                assert min(high_levels) == 90 and max(high_levels) == 100

                assert detail(a,owner).details[0].stage[0].teams[0].total_consume_time==2300
                assert [r.rank_info.player_id for r in ranked(a).rank_info]==[owner] and not ranked(b).rank_info
                with game.lock,db.conn:
                    for left,right in [(owner,friend),(friend,owner)]:
                        db.conn.execute("INSERT INTO friend(player_id,friend_id,friend_status) VALUES(?,?,?)",(left,right,pb.FriendStatus_FRIEND))
                assert [r.rank_info.player_id for r in ranked(b).rank_info]==[owner]
                assert detail(b,owner).details[0].score==160000 and detail(c,owner).status!=ok
                clock[0]+=24*3600_000
                assert start(b,1).status==ok and enter(b,101001).battle_info.stage_index==1 and battle(b).status==ok
                hp=_table("BossRush","boss_rush_stage")[sid]["boss_rush_stage_group_info"][1]["max_h_p"]
                assert leave(b,hp+500).best_total_score==hp and leave(b,hp+500).best_total_score==hp
                ranked_rows=ranked(b).rank_info
                assert [r.rank_info.player_id for r in ranked_rows] == [friend, owner]
                better, lower = (r.rank_info.rank_ratio for r in ranked_rows)
                assert 0 < better < lower <= 10_000
                assert call(a, "BossRushInfo", **fields).info.total_rank_ratio == lower
                assert call(b, "BossRushInfo", **fields).info.total_rank_ratio == better
                assert detail(b, owner).details[0].rank_ratio == lower
                friend_detail = detail(b, friend).details[0]
                assert friend_detail.rank_ratio == better and friend_detail.stage[1].is_passed
                assert not detail(c, stranger).details
                assert start(a,1).status==ok and enter(a,101001).status==ok and battle(a).status==ok
                assert leave(a,27000).status==ok
                clock[0]+=3600_001
                expired=call(a,"BossRushInfo",**fields).info
                assert not expired.challenge_end_time and expired.best_total_score==187000
                assert enter(a,101001).status!=ok and count(owner,131)==available-2
                # Existing surplus is retained, then the following day's recovery tops a low balance up once.
                with game.lock, db.conn:
                    db.set_item_detail(friend, make_item(131, 0, friend).SerializeToString(), 131)
                assert call(b, "BossRushInfo", **fields).status == ok and count(friend, 131) == 0
                clock[0] += 24 * 3600_000
                assert call(b, "BossRushInfo", **fields).status == ok and count(friend, 131) == 3
                assert start(b, 0).status == ok and count(friend, 131) == 2
                assert call(b, "BossRushInfo", **fields).status == ok and count(friend, 131) == 2

                clock[0]+=20*24*3600_000
                assert start(a,0).status==pb.StatusCode_Activity_Close
                with game.lock:
                    season = _table("BossRush", "boss_rush_season")[sid]
                    brackets = _table("BossRush", "boss_rush_rank")[season["season_rank_reward"]]
                for peer, pid in ((a, owner), (b, friend)):
                    ratio = call(peer, "BossRushInfo", **fields).info.total_rank_ratio
                    tier = next(row for row in brackets["boss_rush_rank_group_info"]
                                if row["rank_range"][0] < ratio <= row["rank_range"][1])
                    with game.lock:
                        expected = reward_items(pid, tier["reward_i_d"])
                    mails = [m for m in call(peer, "GetMails").mails if m.model_id == 25]
                    assert len(mails) == 1
                    assert {item.item_id: item.num for item in mails[0].items} == expected
                    balances = {item: count(pid, item) for item in expected}
                    received = call(peer, "OperateMails", operate_type=pb.MailOperateType_CLAIM,
                                    mail_id=mails[0].mail_id)
                    assert received.status == ok
                    assert {item: count(pid, item) - before for item, before in balances.items()} == expected
                    assert len([m for m in call(peer, "GetMails").mails if m.model_id == 25]) == 1
                assert not [m for m in call(c, "GetMails").mails if m.model_id == 25]
        finally:game.stop()
    print("PASS native Boss Rush season/stage/party gates, real battle timestamps, restart, one-time costs, bounded damage, expiry, best-team records, consistent global rankings, daily recovery, single season mail, score-gated rewards and level-scaled module boxes.")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--resources",required=True,type=Path)
    with TemporaryDirectory() as tmp:run(Path(tmp),p.parse_args().resources)
