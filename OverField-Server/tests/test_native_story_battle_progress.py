"""Play every battle-gated main step over the native protocol and recover old progress."""
import argparse
from collections import Counter
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_dungeons import _table, config, progress, reward_items, scene
from private_first_quest import saved
from private_story_catalog import catalog
from test_game_realm import join_after_intro, login, next_msg
from test_native_gacha import call
from utils import db
from utils.pb_create import make_Quest


def stage(player, key, done=False):
    quest = make_Quest(player, key)
    if done:
        quest.status = pb.QuestStatus_Finish
        quest.complete_count = 1
        for condition in quest.conditions:
            condition.progress = _table("Achieve", "achieve")[condition.condition_id]["count_param"]
            condition.status = pb.QuestStatus_Finish
    db.set_quest(player, key, quest.SerializeToString())


def counts(player, items):
    return {key: pb.ItemDetail.FromString(raw).main_item.base_item.num if (
            raw := db.get_item_detail(player, key)) else 0 for key in items}


def goals():
    dungeon_steps, flag_steps = [], []
    extra_types = {pb.EMissionType_DefenderBattle, pb.EMissionType_GatherBattle}
    flags = {stage["relation_i_d"]: (row["scene_i_d"], stage["new_mission_type"])
             for row in _table("Flag", "flag").values() for stage in row["flag_group_info"]
             if stage.get("new_mission_type") in extra_types}
    quests = _table("Quest", "quest")
    conditions = _table("Quest", "condition_set_group")
    achievements = _table("Achieve", "achieve")
    for _, _, steps in catalog().values():
        for quest in steps:
            for group in conditions[quests[quest]["condition_set_group_i_d"]]["quest_condition_set"]:
                for aid in group["achieve_condition_i_d"]:
                    rule = achievements[aid]
                    if rule["new_achieve_condition"] == 6:
                        dungeon_steps.append((quest, rule["param"][0], aid))
                    if rule["new_achieve_condition"] == 4 and rule["param"][0] in flags:
                        flag_steps.append((quest, rule["param"][0], *flags[rule["param"][0]]))
    return dungeon_steps, flag_steps


def run(root, resources):
    users = LocalIdentity(root / "identity.sqlite3")
    profile, legacy, skipped = (users.create_profile(label) for label in ("主线", "旧档", "已全解"))
    server = LocalGameService(users, root, resources, port=0)
    ids = count(410)
    server.start()

    def connect(tag):
        sock, _, player = login(server.port, users.issue_ticket(*tag))
        main, _ = join_after_intro(sock)
        return sock, player, main

    def rpc(sock, request, **params):
        return call(sock, request, next(ids), **params)

    def switch(sock, scene_id):
        assert rpc(sock, "ChangeSceneChannel", scene_id=scene_id).status == pb.StatusCode_OK
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice).data

    try:
        sock, player, _ = connect(profile)
        with sock:
            dungeons, flags = goals()
            assert len(dungeons) == 8
            assert Counter(kind for *_, kind in flags) == {
                pb.EMissionType_DefenderBattle: 11, pb.EMissionType_GatherBattle: 5}
            with server.lock, db.conn:
                db.conn.execute("UPDATE players SET level=50 WHERE player_id=?", (player,))
            for quest, battle, scene_id, kind in flags:
                switch(sock, scene_id)
                with server.lock, db.conn:
                    stage(player, quest)
                args = dict(mission_type=kind, battle_id=battle)
                assert rpc(sock, "FlagBattleStateUpdate", battle_state=pb.Finish, **args).status == pb.StatusCode_BAD_REQ
                assert rpc(sock, "FlagBattleStateUpdate", battle_state=pb.Start,
                           mission_type=pb.EMissionType_NormalBattle, battle_id=battle).status == pb.StatusCode_BAD_REQ
                start = rpc(sock, "FlagBattleStateUpdate", battle_state=pb.Start, **args)
                assert start.status == pb.StatusCode_OK and start.battle_data.type == kind
                serial = next(ids)
                finish = call(sock, "FlagBattleStateUpdate", serial, battle_state=pb.Finish, **args)
                assert finish.status == pb.StatusCode_OK and finish.battle_data.finish_times == 1
                assert finish.dynamic_treasure_box_base_info.box_id == 300000
                assert call(sock, "FlagBattleStateUpdate", serial, battle_state=pb.Finish, **args) == finish
                with server.lock:
                    assert saved(player, quest).status == pb.QuestStatus_Finish
                flags_in_scene = {row.battle_id: row.type for row in switch(sock, scene_id).flags}
                assert flags_in_scene[battle] == kind
                assert rpc(sock, "FlagBattleStateUpdate", battle_state=pb.Start, **args).status == pb.StatusCode_OK
                rerun = rpc(sock, "FlagBattleStateUpdate", battle_state=pb.Finish, **args)
                assert rerun.status == pb.StatusCode_OK and not rerun.HasField("dynamic_treasure_box_base_info")
            successors = {key: following for _, _, steps in catalog().values()
                          for key, following in zip(steps, steps[1:])}
            for quest, dungeon, aid in dungeons:
                switch(sock, config(dungeon)["world_i_d"])
                with server.lock, db.conn:
                    stage(player, quest)
                assert rpc(sock, "DungeonEnter", dungeon_id=dungeon, char1=101001).status == pb.StatusCode_OK
                for monster in scene(dungeon)["MonsterInfos"]:
                    assert rpc(sock, "MonsterDead", monster_id=monster["UnitID"],
                               monster_index=monster.get("Index", 0)).status == pb.StatusCode_OK
                finish = rpc(sock, "DungeonFinish")
                assert finish.status == pb.StatusCode_OK and finish.dungeon_data.finish_times == 1
                with server.lock:
                    assert progress(player, aid) == 1
                    current = saved(player, quest)
                    assert current.status == pb.QuestStatus_Finish and current.conditions[0].progress == 1
                    if following := successors.get(quest):
                        assert saved(player, following).status == pb.QuestStatus_InProgress
                assert rpc(sock, "DungeonExit").status == pb.StatusCode_OK
            switch(sock, 9999)
            keys = ((101057, 11010571, pb.NpcTalkReq.NpcTalkType_Npc),
                    (101066, 11010661, pb.NpcTalkReq.NpcTalkType_Npc),
                    (101132, 1011321, pb.NpcTalkReq.NpcTalkType_Mechanism),
                    (102141, 1021411, pb.NpcTalkReq.NpcTalkType_Mechanism))
            for quest, trigger, kind in keys:
                with server.lock, db.conn:
                    stage(player, quest)
                    expected = reward_items(player, _table("Quest", "quest")[quest]["reward"])
                    start = counts(player, expected)
                for _ in range(2):
                    assert rpc(sock, "NpcTalk", id=trigger, talk_type=kind).status == pb.StatusCode_OK
                with server.lock:
                    assert saved(player, quest).status == pb.QuestStatus_Finish
                    end = counts(player, expected)
                    assert {key: end[key] - balance for key, balance in start.items()} == expected

        for tag, skip in ((legacy, False), (skipped, True)):
            sock, target, _ = connect(tag)
            with sock, server.lock, db.conn:
                stage(target, 101126)
                stage(target, 101066, done=True)
                db.set_dungeon(target, 11110, pb.DungeonData(dungeon_id=11110, finish_times=1).SerializeToString())
                db.conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND system='story_step_repair'", (target,))
                if skip:
                    db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,'reward_code','OFFULLSAVE')",
                                    (target,))
                old = counts(target, {5041102, 100000040})
            for _ in range(2):
                sock, again, main = connect(tag)
                with sock, server.lock:
                    assert target == again
                    current = {quest.quest_id: quest.status for quest in main.quest_detail.quests}
                    assert current[101126] == pb.QuestStatus_Finish and current[101127] == pb.QuestStatus_InProgress
                    assert counts(target, {5041102, 100000040}) == {
                        5041102: old[5041102], 100000040: old[100000040] + int(not skip)}
    finally:
        server.stop()
    print("PASS 16 configured special flag battles, 8 dungeon-gated objectives, 4 immediate prizes and idempotent old-save recovery.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().resources)
