"""Abyss, revival and history assertions driven through the normal native game connection."""
import json


def exercise(a,other,uid,call,sql,legacy,notices):
    from local_game_wire import encode
    from test_game_realm import pb, MsgId

    sid,did,goal=9000001,99030001,17010001
    three_stars, six_stars, fifteen_stars = 17020001, 17020002, 17020005
    realm=lambda *a,**k:call(other,*a,**k)
    ask=lambda *v,**k:call(a,*v,**k)
    def progress(since):
        return {achievement.achieve_id: achievement.count
                for notice in notices[since:] for achievement in notice.achieves}

    info=ask("AbyssInfo")
    assert info.abyss_info.player_id==uid and sid in info.abyss_info.season_info
    ask("DungeonOperate",305)
    ask("AbyssQuestReward",308,season_id=sid,condition_id=goal)
    ask("AbyssQuestReward",308,season_id=sid,condition_id=three_stars)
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
    start=len(notices)
    ask("DungeonFinish")
    assert progress(start)[three_stars]==3 and progress(start)[six_stars]==3
    start=len(notices)
    ask("DungeonFinish")
    assert three_stars not in progress(start)
    ask("DungeonExit")
    reward=ask("AbyssQuestReward",season_id=sid,condition_id=goal)
    assert reward.rewards
    ask("AbyssQuestReward",207,season_id=sid,condition_id=goal)
    start=len(notices)
    assert ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[did].finish_time==timed.consume_time
    assert progress(start)[three_stars]==3 and progress(start)[six_stars]==3
    assert ask("AbyssQuestReward",season_id=sid,condition_id=three_stars).rewards
    ask("AbyssQuestReward",207,season_id=sid,condition_id=three_stars)
    assert [r.player_info.player_id for r in ask("AbyssFriendRank",season_id=sid).rank_list]==[uid]
    assert not realm("AbyssFriendRank",season_id=sid).rank_list
    assert not realm("AbyssAllServerRank",season_id=sid).rank_list
    ask("AbyssAllServerRank",3,season_id=12345)
    # A second authored team must own disjoint characters. The half-time response stays stable
    # until the client switches the active team, then the second clock closes the score.
    previous=pb.DungeonData(dungeon_id=99030008,finish_times=1).SerializeToString().hex()
    sql(f"INSERT INTO of_native_dungeons VALUES({uid},99030008,decode('{previous}','hex')) ON CONFLICT(uid,did) DO UPDATE SET data=excluded.data")
    for character_id in (101002, 101003):
        payload=pb.Character(character_id=character_id,level=1,max_level=10).SerializeToString().hex()
        sql(f"INSERT INTO of_native_econ_characters VALUES({uid},{character_id},decode('{payload}','hex')) ON CONFLICT(uid,character_id) DO NOTHING")
    authored={row["ID"]:row["Born"] for row in
              json.loads((legacy/"resources/data/ScenesConfigAsset.json").read_bytes())["Dungeons"]
              if 99030009 <= row["ID"] <= 99030012}
    for double in range(99030009,99030013):
        ask("AbyssTeamUpdate",dungeon_id=double,abyss_team={"char1":101001})
        ask("AbyssTeamUpdate",3,dungeon_id=double,team_index=1,abyss_team={"char1":101001})
        ask("AbyssTeamUpdate",dungeon_id=double,team_index=1,abyss_team={"char1":101002,"char2":101003})
        opening=ask("DungeonEnter",dungeon_id=double,char1=101001)
        ask("AbyssTeamSwitch",3)
        ask("DungeonOperate")
        half=ask("DungeonOperate",operate_type=1)
        assert ask("DungeonOperate",operate_type=1)==half and half.star==0
        team=ask("AbyssTeamSwitch").team
        for index,character in enumerate((team.char1,team.char2)):
            assert character.char_id==101002+index
            for field,key in (("pos","Position"),("rot","Rotation")):
                expected=pb.Vector3(**{axis:round(value * 100)
                                      for axis,value in authored[double][index][key].items()})
                assert getattr(character,field)==expected,(double,index,field,character,expected)
        if double==99030010:
            moved=pb.Vector3(x=799,y=899,z=23)
            update=pb.PlayerSceneRecordReq()
            update.data.char_recorder_data_lst.add(char_id=101002,pos=moved)
            a.sendall(encode(MsgId.PlayerSceneRecordReq,update.SerializeToString(),65))
            assert ask("AbyssTeamSwitch").team.char1.pos==moved
        ask("DungeonFinish")
        assert ask("DungeonOperate",operate_type=1).star==3
        if double==99030010:
            # Repeating the same entry preserves the active half and lead pose.
            repeated=ask("DungeonEnter",dungeon_id=double,char1=101001)
            assert repeated.dungeon_data.enter_times==opening.dungeon_data.enter_times
            assert repeated.team.char1.char_id==101002 and repeated.team.char1.pos==moved
            # Explicit restart begins a fresh visit at the authored upper pose.
            restarted=ask("DungeonRepeatEnter",char1=101001)
            assert restarted.dungeon_data.enter_times==opening.dungeon_data.enter_times+1
            assert restarted.team.char1.char_id==101001
            assert restarted.team.char1.pos==opening.team.char1.pos
            assert restarted.team.char1.rot==opening.team.char1.rot
            ask("AbyssTeamSwitch",3)
        ask("DungeonExit")
        score=ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info[double]
        assert len(score.abyss_teams)==2 and score.finish_time>=half.consume_time
    # A second difficulty's record for one floor must never add another three stars.
    ask("DungeonEnter",dungeon_id=did,char1=101001)
    ask("DungeonOperate",bonus_type=1)
    ask("DungeonFinish")
    ask("DungeonOperate",operate_type=1,bonus_type=1)
    ask("DungeonExit")
    start=len(notices)
    assert ask("AbyssInfo").abyss_info.season_info[sid].dungeon_info50[did].finish_time
    assert progress(start)[fifteen_stars]==15 and progress(start)[17020006]==15
    ask("AbyssQuestReward",308,season_id=sid,condition_id=17020006)
    assert ask("AbyssQuestReward",season_id=sid,condition_id=fifteen_stars).rewards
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
    print("PASS native Abyss timers, star notices and one-time claims, mode deduplication, authored lower-half poses on floors 9–12, private leaderboard and revival limits")
