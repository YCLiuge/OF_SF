"""Abyss, revival and history assertions driven through the normal native game connection."""
import json
from time import sleep


def exercise(a,other,uid,other_uid,call,sql,legacy):
    from test_game_realm import pb
    sid,did,goal=9000001,99030001,17010001
    realm=lambda *a,**k:call(other,*a,**k)
    ask=lambda *v,**k:call(a,*v,**k)
    info=ask("AbyssInfo")
    assert info.abyss_info.player_id==uid and sid in info.abyss_info.season_info
    ask("DungeonOperate",305)
    ask("AbyssQuestReward",308,season_id=sid,condition_id=goal)
    ask("AbyssTeamUpdate",3,dungeon_id=did,abyss_team={"char1":99999})
    ask("AbyssTeamUpdate",3,dungeon_id=did,team_index=1,abyss_team={"char1":101001})
    ask("AbyssTeamUpdate",dungeon_id=did,abyss_team={"char1":101001})
    planned=ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[did]
    assert not planned.finish_time and planned.abyss_teams[0].char1==101001
    ask("DungeonEnter",dungeon_id=did,char1=101001)
    ask("DungeonOperate",3,operate_type=1)
    ask("DungeonOperate")
    timed=ask("DungeonOperate",operate_type=1)
    assert 0<timed.consume_time<120000 and timed.star==3
    assert ask("DungeonOperate",operate_type=1)==timed
    assert not ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[did].finish_time
    ask("DungeonFinish");ask("DungeonFinish");ask("DungeonExit")
    reward=ask("AbyssQuestReward",season_id=sid,condition_id=goal)
    assert reward.rewards
    ask("AbyssQuestReward",207,season_id=sid,condition_id=goal)
    assert ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[did].finish_time==timed.consume_time
    assert [r.player_info.player_id for r in ask("AbyssFriendRank",season_id=sid).rank_list]==[uid]
    assert not realm("AbyssFriendRank",season_id=sid).rank_list
    assert not realm("AbyssAllServerRank",season_id=sid).rank_list
    ask("AbyssAllServerRank",3,season_id=12345)
    # A second authored team must own disjoint characters. The half-time response stays stable
    # until the client switches the active team, then the second clock closes the score.
    double=99030009
    previous=pb.DungeonData(dungeon_id=99030008,finish_times=1).SerializeToString().hex()
    sql(f"INSERT INTO of_native_dungeons VALUES({uid},99030008,decode('{previous}','hex')) ON CONFLICT(uid,did) DO UPDATE SET data=excluded.data")
    second=pb.Character(character_id=101002,level=1,max_level=10).SerializeToString().hex()
    sql(f"INSERT INTO of_native_econ_characters VALUES({uid},101002,decode('{second}','hex')) ON CONFLICT(uid,character_id) DO NOTHING")
    ask("AbyssTeamUpdate",dungeon_id=double,abyss_team={"char1":101001})
    ask("AbyssTeamUpdate",3,dungeon_id=double,team_index=1,abyss_team={"char1":101001})
    ask("AbyssTeamUpdate",dungeon_id=double,team_index=1,abyss_team={"char1":101002})
    ask("DungeonEnter",dungeon_id=double,char1=101001)
    ask("AbyssTeamSwitch",3);ask("DungeonOperate")
    half=ask("DungeonOperate",operate_type=1);assert ask("DungeonOperate",operate_type=1)==half
    assert ask("AbyssTeamSwitch").team.char1.char_id==101002
    ask("DungeonFinish");assert ask("DungeonOperate",operate_type=1).star==3
    ask("DungeonExit")
    score=ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[double]
    assert len(score.abyss_teams)==2 and score.finish_time>=half.consume_time
    # Under the original 3-use limit only the first three revivals consume a use this visit.
    training=11101
    ask("DungeonEnter",dungeon_id=training,char1=101001)
    cfg=json.loads((legacy/"resources/data/Dungeon.json").read_bytes())
    stage=next(x for x in cfg["dungeon"]["datas"] if x["i_d"]==training)
    for _ in range(stage.get("respawn_times",0)):
        ask("CharacterDead",character_id=101001);ask("CharacterDead",character_id=101001)
        ask("CharacterRevive",character_id=101001)
    ask("CharacterDead",character_id=101001);ask("CharacterRevive",2,character_id=101001)
    assert ask("DungeonEnter",dungeon_id=training,char1=101001).team.char1.is_dead
    ask("DungeonExit")
    assert not ask("DungeonEnter",dungeon_id=training,char1=101001).team.char1.is_dead
    ask("DungeonExit")
    print("PASS native Abyss clocks, selected team, first clear, claim replay, private leaderboard and scoped revival limits")
