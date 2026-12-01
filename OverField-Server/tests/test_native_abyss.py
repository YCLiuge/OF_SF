"""Exercise saved Abyss teams, real timed visits, personal rewards and ranking privacy."""
import argparse
from itertools import count
from pathlib import Path
from dataclasses import replace
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService,pb
from local_identity import LocalIdentity
from test_game_realm import login,join_after_intro,next_msg
from test_native_gacha import MsgId, call, encode, receive
from utils import db


def run(root,resources):
    identity=LocalIdentity(root/"identity.sqlite3")
    player=identity.create_profile("深渊测试一")
    other=identity.create_profile("深渊测试二")
    host=LocalGameService(identity,root,resources,port=0)
    seq=count(80)

    def enter(profile):
        sock,_,pid=login(host.port,identity.issue_ticket(*profile))
        join_after_intro(sock)
        return sock,pid

    def ask(sock,name,**args):
        return call(sock,name,next(seq),**args)

    def read_progress(sock):
        packet = next(seq)
        sock.sendall(encode(MsgId.AbyssInfoReq,pb.AbyssInfoReq().SerializeToString(),packet))
        achieved = {}
        for _ in range(256):
            head,raw = receive(sock)
            if head.msg_id == MsgId.AchieveNotice:
                achieved.update((a.achieve_id,a.count) for a in pb.AchieveNotice.FromString(raw).achieves)
            if head.msg_id == MsgId.AbyssInfoRsp and head.packet_id == packet:
                return achieved,pb.AbyssInfoRsp.FromString(raw)
        raise AssertionError("Missing AbyssInfo response")

    sid,did,aid=9000001,99030001,17010001
    host.start()
    try:
        p,pid=enter(player)
        q,qid=enter(other)
        with p,q:
            assert ask(p,"AbyssInfo").abyss_info.player_id==pid
            assert ask(p,"DungeonOperate").status==pb.StatusCode_PlayerNotInDungeon
            assert ask(p,"PlayerLevelReward",level=1).status==pb.StatusCode_OK
            assert ask(p,"PlayerLevelReward",level=50).status==pb.StatusCode_PLAYER_LEVEL_LIMIT
            assert ask(p,"AbyssQuestReward",season_id=sid,condition_id=aid).status==pb.StatusCode_DungeonCantReward
            assert ask(p,"AbyssTeamUpdate",dungeon_id=did,abyss_team={"char1":9999}).status==pb.StatusCode_BAD_REQ
            assert ask(p,"AbyssTeamUpdate",dungeon_id=did,team_index=1,abyss_team={"char1":101001}).status==pb.StatusCode_BAD_REQ
            assert ask(p,"AbyssTeamUpdate",dungeon_id=did,abyss_team={"char1":101001}).status==pb.StatusCode_OK
            planned=ask(p,"AbyssInfo").abyss_info.season_info[sid].dungeon_info[did]
            assert not planned.finish_time and planned.abyss_teams[0].char1==101001
            assert ask(p,"DungeonEnter",dungeon_id=did,char1=101001).status==pb.StatusCode_OK
            assert ask(p,"DungeonOperate",operate_type=1).status==pb.StatusCode_BAD_REQ
            assert ask(p,"DungeonOperate").status==pb.StatusCode_OK
            timed=ask(p,"DungeonOperate",operate_type=1)
            assert timed.status==pb.StatusCode_OK and 0<timed.consume_time<100000 and timed.star==3
            assert ask(p,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_MODULE_CLOSE
            with host.lock:
                for session in host.active.values():
                    session.realm_rules=replace(session.realm_rules,dungeon_star_reward_id=101)
            assert ask(p,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_DungeonCantReward
            assert ask(p,"DungeonStarReward",dungeon_id=777777).status==pb.StatusCode_CFG_NOT_FOUND
            assert ask(p,"DungeonOperate",operate_type=1)==timed
            assert not ask(q,"AbyssAllServerRank",season_id=sid).rank_list
            assert ask(p,"DungeonFinish").status==pb.StatusCode_OK
            assert ask(q,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_DungeonCantReward
            with host.lock:
                session=next(s for s in host.active.values() if s.player_id==pid)
                session.realm_rules=replace(session.realm_rules,dungeon_star_reward_id=999999998)
            assert ask(p,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_CFG_NOT_FOUND
            with host.lock:
                session.realm_rules=replace(session.realm_rules,dungeon_star_reward_id=101)
            prize=ask(p,"DungeonStarReward",dungeon_id=did)
            assert prize.status==pb.StatusCode_OK and len(prize.rewards)==1
            assert prize.rewards[0].main_item.item_id==102 and prize.rewards[0].main_item.base_item.num==10
            assert ask(p,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_REPEAT_GET_REWARD
            reward=ask(p,"AbyssQuestReward",season_id=sid,condition_id=aid)
            assert reward.status==pb.StatusCode_OK and reward.rewards
            assert ask(p,"AbyssQuestReward",season_id=sid,condition_id=aid).status==pb.StatusCode_REPEAT_GET_REWARD
            assert ask(q,"AbyssQuestReward",season_id=sid,condition_id=aid).status==pb.StatusCode_DungeonCantReward
            assert ask(p,"AbyssQuestReward",season_id=sid,condition_id=17020001).status==pb.StatusCode_OK
            assert ask(p,"DungeonExit").status==pb.StatusCode_OK
            entry=ask(p,"AbyssInfo").abyss_info.season_info[sid].dungeon_info[did]
            assert entry.finish_time==timed.consume_time and entry.abyss_teams[0].char1==101001
            world=ask(q,"AbyssAllServerRank",season_id=sid)
            assert not world.rank_list  # National help 1004 ranks rotating areas, separately per difficulty.
            assert not ask(q,"AbyssFriendRank",season_id=sid).rank_list
            with host.lock,db.conn:
                db.conn.executemany("INSERT INTO friend(player_id,friend_id,friend_status) VALUES(?,?,2)",
                                    [(pid,qid),(qid,pid)])
            assert [r.player_info.player_id for r in ask(q,"AbyssFriendRank",season_id=sid).rank_list] == [pid]
            # One old stage has only a clear count. Another only has a verified score.
            with host.lock,db.conn:
                db.conn.execute("DELETE FROM achieve WHERE player_id=? AND achieve_id=?", (pid,aid))
                saved_dungeon = db.get_dungeon(pid,did)
                db.conn.execute("DELETE FROM dungeons WHERE player_id=? AND dungeon_id=?", (pid,did))
                old = pb.DungeonData(dungeon_id=did+1,finish_times=1)
                db.set_dungeon(pid,old.dungeon_id,old.SerializeToString())
            clear_counts, state = read_progress(p)
            assert clear_counts[aid] == clear_counts[aid+1] == 1 and aid+2 not in clear_counts
            assert state.abyss_info.season_info[sid].dungeon_info[did].finish_time == timed.consume_time
            assert did+1 not in state.abyss_info.season_info[sid].dungeon_info
            with host.lock,db.conn:
                db.set_dungeon(pid,did,saved_dungeon)
            assert ask(p,"AbyssQuestReward",season_id=sid,condition_id=aid+1).status == pb.StatusCode_OK
            live = state.in_progress_season_id
            assert live != 1
            with host.lock:
                from private_abyss import windows,stages
                rotating = [r["dungeon_i_d"] for r in stages(windows()[live])]
            for stage_id in rotating:
                assert ask(q,"DungeonEnter",dungeon_id=stage_id,char1=101001).status==pb.StatusCode_OK
                assert ask(q,"DungeonExit").status==pb.StatusCode_OK
            assert ask(q,"DungeonEnter",dungeon_id=did+3,char1=101001).status==pb.StatusCode_DungeonUnlock
            assert ask(q,"DungeonEnter",dungeon_id=stages(windows()[1])[0]["dungeon_i_d"],char1=101001).status==pb.StatusCode_DungeonUnlock
            # Populate archived stage records to check completed-board qualification,
            # challenge exclusion, difficulty isolation and privacy without advancing the live clock.
            with host.lock,db.conn:
                from private_abyss import windows,stages
                stage_ids=[r["dungeon_i_d"] for r in stages(windows()[1]) if not r.get("is_challenge_dungeon")]
                sample=pb.Team(char1=101001).SerializeToString()
                db.conn.executemany("INSERT INTO pc_abyss_scores VALUES(?,?,?,?,?,?,?,NULL)",
                                    [(1,0,pid,x,100,3,sample) for x in stage_ids[:-1]])
            with host.lock,db.conn:
                db.conn.executemany("INSERT INTO pc_abyss_scores VALUES(?,?,?,?,?,?,?,NULL)",
                     [(1,0,pid,888,15,1,sample)]+[(1,0,qid,x,0,0,sample) for x in stage_ids])
            assert not ask(q,"AbyssAllServerRank",season_id=1).rank_list
            assert [r.player_info.player_id for r in ask(q,"AbyssFriendRank",season_id=1).rank_list] == [pid]
            with host.lock,db.conn:
                db.conn.execute("INSERT INTO pc_abyss_scores VALUES(?,?,?,?,?,?,?,NULL)",(1,0,pid,stage_ids[-1],100,3,sample))
            assert ask(q,"AbyssAllServerRank",season_id=1).rank_list[0].total_time==100*len(stage_ids)
            assert not ask(q,"AbyssAllServerRank",season_id=1,bonus_type=pb.BONUS_50).rank_list
            with host.lock,db.conn:
                db.set_players_info(pid,"hide_value",pb.HideType_Abyss_Rank_Type)
            assert not ask(q,"AbyssAllServerRank",season_id=1).rank_list
            assert not ask(q,"AbyssFriendRank",season_id=1).rank_list
            # Only the current Extreme leaderboard licenses overhead titles.
            from private_abyss import invalidate_titles, permitted
            with host.lock, db.conn:
                db.set_players_info(pid, "hide_value", 0)
                extreme = [r["dungeon_i_d"] for r in stages(windows()[live]) if permitted(r,pb.BONUS_0)]
                competitors = [pid, qid, *range(2000000,2000050)]
                db.conn.executemany("INSERT INTO players(player_id,player_name,create_time) VALUES(?,'深渊测试角色',0)",
                                    ((i,) for i in competitors[2:]))
                db.conn.executemany("INSERT INTO pc_abyss_scores VALUES(?,?,?,?,?,?,?,NULL)",
                    ((live,pb.BONUS_0,i,dungeon,elapsed,3,sample)
                     for elapsed,i in enumerate(competitors, 1) for dungeon in extreme))
                invalidate_titles()
            top = ask(p,"AbyssAllServerRank",season_id=live,bonus_type=pb.BONUS_0).rank_list
            assert len(top) == 50 and [r.player_info.player_id for r in top[:2]] == [pid,qid]
            ask(p,"PlayerPing")
            assert next_msg(p,MsgId.AbyssServerRankNotice,pb.AbyssServerRankNotice).rank == 1
            for _ in range(40):
                scene = next_msg(q, MsgId.ServerSceneSyncDataNotice, pb.ServerSceneSyncDataNotice)
                if any(a.action_type == pb.SceneActionType_UPDATE_ABYSS_RANK and a.player.abyss_rank == 1
                       for event in scene.data if event.player_id == pid for a in event.server_data):
                    break
            else:
                raise AssertionError("Missing peer's native overhead title")
            ask(q,"PlayerPing")
            assert next_msg(q,MsgId.AbyssServerRankNotice,pb.AbyssServerRankNotice).rank == 2
            notice = {MsgId.AbyssServerRankNotice: pb.AbyssServerRankNotice}
            from test_native_events import rpc
            # The rank privacy setting clears the actor's title, then the next heartbeat promotes #2.
            result, messages = rpc(p, "ChangeHideType", next(seq), notices=notice, hide_type=pb.HideType_Abyss_Rank_Type)
            assert result.status == pb.StatusCode_OK
            if not messages:
                messages = [next_msg(p, MsgId.AbyssServerRankNotice, pb.AbyssServerRankNotice)]
            assert messages[-1].rank == 0
            ask(q,"PlayerPing")
            assert next_msg(q,MsgId.AbyssServerRankNotice,pb.AbyssServerRankNotice).rank == 1
            # Place a second owned character in the test roster to exercise the original switch.
            double=99030009
            with host.lock,db.conn:
                previous=pb.DungeonData(dungeon_id=99030008,finish_times=1)
                db.set_dungeon(pid,previous.dungeon_id,previous.SerializeToString())
                from private_gacha import award
                award(pid,101002,pb.ItemDetail(),pb.PackNotice())
            assert ask(p,"AbyssTeamUpdate",dungeon_id=double,abyss_team={"char1":101001}).status==pb.StatusCode_OK
            assert ask(p,"AbyssTeamUpdate",dungeon_id=double,team_index=1,abyss_team={"char1":101001}).status==pb.StatusCode_BAD_REQ
            assert ask(p,"AbyssTeamUpdate",dungeon_id=double,team_index=1,abyss_team={"char1":101002}).status==pb.StatusCode_OK
            assert ask(p,"DungeonEnter",dungeon_id=double,char1=101001).status==pb.StatusCode_OK
            assert ask(p,"DungeonOperate").status==pb.StatusCode_OK
            half=ask(p,"DungeonOperate",operate_type=1)
            assert half.status==pb.StatusCode_OK and not half.star
            assert ask(p,"DungeonOperate",operate_type=1)==half
            second=ask(p,"AbyssTeamSwitch")
            assert second.status==pb.StatusCode_OK and second.team.char1.char_id==101002
            assert ask(p,"DungeonFinish").status==pb.StatusCode_OK
            assert ask(p,"DungeonOperate",operate_type=1).star==3
        host.stop()
        host.start()
        p,same=enter(player)
        with p:
            assert same==pid
            assert ask(p,"DungeonStarReward",dungeon_id=did).status==pb.StatusCode_REPEAT_GET_REWARD
            progress, _ = read_progress(p)
            assert progress[aid] == progress[aid+1] == 1
            saved=ask(p,"AbyssInfo").abyss_info.season_info[sid].dungeon_info
            assert saved[did].finish_time==timed.consume_time and len(saved[double].abyss_teams)==2
    finally:
        host.stop()
    print("PASS native Abyss solo/double, timer ordering, seasonal ranks and privacy, receipt, restart and level rewards.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",required=True,type=Path)
    with TemporaryDirectory() as tmp:
        run(Path(tmp),parser.parse_args().resources)
