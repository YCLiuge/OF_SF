"""Three native TCP players finish both national PC team courses with a fourth player on another channel."""
import argparse
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode,receive
from local_identity import LocalIdentity
from private_arcade_wallet import wallet
import private_mp_rooms as rooms
import realm_uids
from test_game_realm import join_after_intro,login
from utils import db
from utils.pb_create import make_item


def run(root,resources):
    identity=LocalIdentity(root/"identity.sqlite3")
    host=LocalGameService(identity,root,resources,port=0)
    profiles=[identity.create_profile("联机"+str(i)) for i in range(4)]
    host.start()
    seq=100
    tracked=("MPPlayRoomEventNotice","MPRoomEnterNotice","MPPlayRoomSettlementNotice","SceneMPBeaconNotice",
             "MPBeaconCanStartNotice","MPRoomAssignHostNotice","MPRoomDismissNotice","MPPlayRoomExitNotice","CollapseFailNotice",
             "SceneDataNotice","PlayerMPGameNotice")
    classes={getattr(MsgId,n):getattr(pb,n) for n in tracked}
    collected={}
    def call(s,name,**kwargs):
        nonlocal seq
        seq+=1
        s.sendall(encode(getattr(MsgId,name+"Req"),getattr(pb,name+"Req")(**kwargs).SerializeToString(),seq))
        while True:
            head,data=receive(s)
            if head.msg_id==getattr(MsgId,name+"Rsp") and head.packet_id==seq:
                return getattr(pb,name+"Rsp").FromString(data)
            if head.msg_id in classes:collected[s].append(classes[head.msg_id].FromString(data))
    def history(s,key):
        call(s,"PlayerPing")
        return [msg for msg in collected[s] if msg.DESCRIPTOR.name==key]
    def ok(s,name,**kwargs):
        result=call(s,name,**kwargs)
        assert result.status==pb.StatusCode_OK,(name,pb.StatusCode.Name(result.status))
        return result
    def open_course(a,b,c,outsider,cuids):
        team=rooms_team
        captain=next(p for p in host.active.values() if p.player_id==cuids[0])
        pos=captain.scene_player.team.char1.pos
        rot=captain.scene_player.team.char1.rot
        assert call(b,"MPBeaconAction",action=1,position=pos).status==pb.StatusCode_MP_TEAM_NOT_LEADER
        place=ok(a,"MPBeaconAction",action=1,position=pos,rotation=rot)
        assert set(place.beacon.members)==set(cuids) and not place.beacon.can_start
        assert call(a,"MPBeaconAction",action=1,position=pos).status==pb.StatusCode_MP_BEACON_DUPLICATED
        assert not history(outsider,"SceneMPBeaconNotice")
        assert call(a,"MPGameStart").status==pb.StatusCode_MP_TEAM_NOT_READY
        ok(a,"MPBeaconAction",action=4)
        ok(b,"MPBeaconPlayerReady",team_id=team,is_ready=True)
        cancelled=ok(a,"MPBeaconAction",action=1,position=pos,rotation=rot).beacon
        assert cancelled.status==pb.MPBeaconStatus_PLACED and not cancelled.members[cuids[1]]
        assert cancelled.position==place.beacon.position and cancelled.rotation==place.beacon.rotation
        assert history(b,"SceneMPBeaconNotice")[-1].beacons[cuids[0]]==cancelled
        ok(a,"MPBeaconAction",action=4)
        for sock in (b,c):ok(sock,"MPBeaconPlayerReady",team_id=team,is_ready=True)
        assert history(a,"MPBeaconCanStartNotice")[-1].can_start
        coins=wallet(cuids[0],117)
        room=ok(a,"MPGameStart")
        assert wallet(cuids[0],117)==coins-1 and room.team_id==team
        assert call(a,"MPGameStart").status==pb.StatusCode_MP_TEAM_GAME_STARTED and wallet(cuids[0],117)==coins-1
        assert call(b,"MPTeamQuit").status==pb.StatusCode_MP_TEAM_GAME_STARTED
        assert call(outsider,"MPPlayRoomReady",ready=True).status==pb.StatusCode_PLAYER_NOT_IN_MP_ROOM
        for sock in (a,b,c):ok(sock,"MPPlayRoomReady",ready=True)
        return team,history(b,"MPRoomEnterNotice")[-1],rooms.round_for(team)["start"]
    def connect(stack,i, *, reconnect=False):
        s,_,uid=login(host.port,identity.issue_ticket(*profiles[i]),reconnect=reconnect)
        stack.enter_context(s)
        join_after_intro(s)
        collected[s]=[]
        return s,uid
    def disconnect(sock,uid):
        sock.close()
        with host.slot_available:
            assert host.slot_available.wait_for(
                lambda: all(peer.player_id != uid for peer in host.active.values()), timeout=5)
    try:
        with ExitStack() as stack:
            (a,aa),(b,bb),(c,cc),(o,oo)=[connect(stack,i) for i in range(4)]
            missing_team = call(a,"MPBeaconAction",action=pb.MPBeaconAction_MOVE)
            assert missing_team.status==pb.StatusCode_MP_NOT_IN_TEAM
            assert not any(n.DESCRIPTOR.name=="SceneMPBeaconNotice" for n in collected[a])
            clear = history(a,"SceneMPBeaconNotice")[-1].beacons
            assert set(clear)=={aa} and not clear[aa].ListFields()
            assert not history(b,"SceneMPBeaconNotice")

            ok(o,"ChangeSceneChannel",scene_id=9999,channel_label=2)
            r=ok(a,"MPTeamCreate",team_name="广场游戏",mode_id=1001,sub_mode_id=100101,character_id=101001)
            rooms_team=r.team_detail.base.team_id
            captain=next(p for p in host.active.values() if p.player_id==aa)
            pos=captain.scene_player.team.char1.pos
            for action in (pb.MPBeaconAction_RETRIVE,pb.MPBeaconAction_CALL_IN):
                assert call(a,"MPBeaconAction",action=action).status==pb.StatusCode_MP_BEACON_NOT_EXIST
            assert call(a,"MPBeaconAction",action=2,position=pos).status==pb.StatusCode_MP_BEACON_NOT_EXIST
            assert rooms.beacon_for(rooms_team) is None
            clears = history(a,"SceneMPBeaconNotice")[1:]
            assert len(clears)==2 and all(set(n.beacons)=={aa} and not n.beacons[aa].ListFields() for n in clears)
            assert not history(b,"SceneMPBeaconNotice")
            picked=ok(a,"MPBeaconAction",action=2).beacon
            assert picked.status==pb.MPBeaconStatus_MOVING and picked.position==pos
            assert call(a,"MPBeaconAction",action=4).status==pb.StatusCode_MP_BEACON_CANNOT_CALL_IN
            assert call(b,"MPTeamJoin",team_id=aa,character_id=101001).status==pb.StatusCode_MP_TEAM_CANNOT_JOIN
            assert ok(a,"MPBeaconAction",action=3).beacon.status==pb.MPBeaconStatus_UNPLACED
            assert call(a,"MPBeaconAction",action=3).status==pb.StatusCode_MP_BEACON_NOT_EXIST
            ok(a,"MPBeaconAction",action=2)
            placed=ok(a,"MPBeaconAction",action=1,position=pos).beacon
            assert placed.status==pb.MPBeaconStatus_PLACED and placed.owner_id==aa
            assert call(a,"MPGameStart").status==pb.StatusCode_MP_TEAM_MEMBER_NOT_ENOUGH
            # A historical native alias must address the same visible beacon on both sides of the wire.
            alias=8400123
            with patch.dict(realm_uids._legacy,{aa:alias}),patch.dict(realm_uids._reversed,{alias:aa}):
                ok(a,"MPBeaconAction",action=2)
                moved=pb.Vector3()
                moved.CopyFrom(pos)
                moved.x+=15
                rotation=pb.Vector3(y=72)
                placed=ok(a,"MPBeaconAction",action=1,position=moved,rotation=rotation).beacon
                assert placed.position==moved and placed.rotation==rotation
                live=history(b,"SceneMPBeaconNotice")[-1].beacons
                assert set(live)=={alias} and live[alias]==placed and placed.owner_id==alias
                ok(c,"ChangeSceneChannel",scene_id=9999,channel_label=2)
                ok(c,"ChangeSceneChannel",scene_id=9999,channel_label=1)
                snapshot=history(c,"SceneDataNotice")[-1].data.m_p_beacons
                assert list(snapshot)==[placed]
                joined=ok(b,"MPTeamJoin",team_id=alias,character_id=101001)
                assert joined.team_detail.base.team_id==rooms_team
            assert call(o,"MPTeamJoin",team_id=rooms_team,character_id=101001).status==pb.StatusCode_MP_TEAM_CANNOT_JOIN
            ok(c,"MPTeamJoin",team_id=rooms_team,character_id=101001)
            assert ok(b,"MPTeamInfo").team_detail.base.team_id==rooms_team
            with patch.dict(realm_uids._legacy,{aa:alias}),patch.dict(realm_uids._reversed,{alias:aa}):
                ok(a,"MPBeaconAction",action=3)
                for observer in (a,b,c):
                    withdrawn=history(observer,"SceneMPBeaconNotice")[-1].beacons
                    assert set(withdrawn)=={alias} and not withdrawn[alias].ListFields()
            assert call(b,"MPSwapCharacter",character_id=999).status==pb.StatusCode_MP_CHARACTER_INVALID
            assert call(b,"MPSwapCharacter",character_id=101001).status==pb.StatusCode_MP_CHARACTER_UNCHANGED
            with host.lock,db.conn:
                for uid in (aa,bb,cc):
                    db.set_item_detail(uid,make_item(117,6,uid).SerializeToString(),117)
                benched = 101003
                db.add_character(bb,benched)
            changed=ok(b,"MPSwapCharacter",character_id=benched)
            assert changed.new_info.character.character_id==benched
            for member in (a,c):
                roster=ok(member,"MPTeamInfo").team_detail.members.members
                assert roster[bb].player_info.character.character_id==benched
            assert call(o,"MPSwapCharacter",character_id=benched).status==pb.StatusCode_MP_NOT_IN_TEAM
            # Disconnect a player after all three rally, before loading the course.
            ok(a,"MPBeaconAction",action=1,position=pos)
            ok(a,"MPBeaconAction",action=4)
            for sock in (b,c):
                ok(sock,"MPBeaconPlayerReady",team_id=rooms_team,is_ready=True)
            assert history(a,"MPBeaconCanStartNotice")[-1].can_start
            disconnect(c,cc)
            assert not history(a,"MPBeaconCanStartNotice")[-1].can_start
            assert call(a,"MPGameStart").status==pb.StatusCode_MP_TEAM_NOT_READY
            c,rejoined=connect(stack,2,reconnect=True)
            assert rejoined==cc and ok(c,"MPTeamInfo").team_detail.base.team_id==rooms_team
            ok(c,"MPBeaconPlayerReady",team_id=rooms_team,is_ready=True)
            assert history(a,"MPBeaconCanStartNotice")[-1].can_start

            # A missing loader cancels the pending round and lets the party rally again.
            assert ok(a,"MPGameStart").team_id==rooms_team
            for sock in (a,b):
                ok(sock,"MPPlayRoomReady",ready=True)
            assert rooms.round_for(rooms_team)["start"]==0
            disconnect(c,cc)
            assert not rooms.in_game(rooms_team)
            for sock in (a,b):
                assert history(sock,"MPRoomDismissNotice")[-1].team_id==rooms_team
                assert history(sock,"SceneMPBeaconNotice")[-1].beacons[aa].status==pb.MPBeaconStatus_PLACED
            c,rejoined=connect(stack,2,reconnect=True)
            assert rejoined==cc and ok(c,"MPTeamInfo").team_detail.base.team_id==rooms_team
            ok(a,"MPBeaconAction",action=3)

            # The largest native course has more objects than one connection\'s 128-frame outbox.
            with patch("private_mp_rooms.random.choice",return_value=10010106):
                team,enter,started=open_course(a,b,c,o,(aa,bb,cc))
            count=rooms.round_for(team)["entities"]
            assert count==135
            assert list(enter.room_info.destroy_object.remain_object_list)==list(range(1,count+1))
            assert 10010101<=enter.game_mode_info.gameplay_id<=10010110
            assert [e.event_type for n in history(a,"MPPlayRoomEventNotice") for e in n.events][-2:]==[1,2]
            # Successful rounds keep their state when an admitted player reconnects.
            disconnect(b,bb)
            assert rooms.round_for(team)["start"]==started
            b,rejoined=connect(stack,1,reconnect=True)
            assert rejoined==bb and ok(b,"MPTeamInfo").team_detail.base.team_id==team
            def smash(index):return pb.MPPlayRoomEvent(event_type=4,id=index)
            before={uid:wallet(uid,121) for uid in (aa,bb,cc,oo)}
            with patch("private_mp_rooms.millis",return_value=started+20):
                assert call(a,"MPPlayRoomEvent",events=[smash(1),smash(count+1)]).status==pb.StatusCode_BAD_REQ
                assert not rooms.round_for(team)["objects"]
                ok(b,"MPPlayRoomEvent",events=[smash(1)])
                ok(b,"MPPlayRoomEvent",events=[smash(1)])
                ok(c,"MPPlayRoomExit")
                ok(a,"MPPlayRoomEvent",events=[smash(i) for i in range(2,count+1)])
                settle=history(b,"MPPlayRoomSettlementNotice")[-1]
                for client in (a,b):
                    batches=[list(msg.events) for msg in history(client,"MPPlayRoomEventNotice")
                             if msg.events and msg.events[0].event_type==4]
                    assert [len(batch) for batch in batches]==[1,count-1]
                    assert [(ev.id,ev.count,ev.player_id) for ev in batches[-1]]==[(i,i,aa) for i in range(2,count+1)]
                assert settle.rank.star==3 and {q.player_id:q.count for q in settle.rank.destroy_object}=={aa:count-1,bb:1,cc:0}
                assert settle.rewards[0].main_item.base_item.num==1500 and wallet(aa,121)==before[aa]+1500
                assert wallet(bb,121)==before[bb]+1500 and wallet(cc,121)==before[cc] and wallet(oo,121)==before[oo]
                assert call(a,"MPPlayRoomEvent",events=[smash(1)]).status==pb.StatusCode_MP_NOT_STARTING
                assert ok(a,"MPPlayRoomRewardInfo").score_week_remain==5000000-1500
            for sock in (a,b):ok(sock,"MPPlayRoomExit")
            assert not rooms.in_game(team)
            ok(a,"MPTeamGameModeChange",mode_id=1002,sub_mode_id=100201)
            team,enter,started=open_course(a,b,c,o,(aa,bb,cc))
            assert 10020101<=enter.game_mode_info.gameplay_id<=10020110
            assert list(enter.room_info.magic_platform.show_platform_list)==[1]
            count=rooms.round_for(team)["entities"]
            with patch("private_mp_rooms.millis",return_value=started+100):
                for sock in (a,b,c):
                    ok(sock,"MPPlayRoomEvent",events=[pb.MPPlayRoomEvent(event_type=7,id=i) for i in range(1,count+1)])
                ranks=history(b,"MPPlayRoomSettlementNotice")[-1].rank
                assert ranks.star==3 and {r.player_id for r in ranks.magic_platform}=={aa,bb,cc}
            for sock in (a,b,c):ok(sock,"MPPlayRoomExit")
            def select(sock, text="/collapse"):
                return call(sock,"SendChatMsg",type=pb.ChatChannel_Default,text=text)
            assert select(a).status==pb.StatusCode_MODULE_CLOSE
            with host.lock:
                for peer in host.active.values():
                    peer.realm_rules=replace(peer.realm_rules,enable_collapse_rooms=1)
            assert select(o).status==pb.StatusCode_MP_NOT_IN_TEAM
            assert select(b).status==pb.StatusCode_MP_TEAM_NOT_LEADER
            assert select(a).status==pb.StatusCode_OK
            assert select(a,"/collapse cancel").status==pb.StatusCode_OK
            assert select(a).status==pb.StatusCode_OK
            ok(a,"MPBeaconAction",action=3)
            team,entered,started=open_course(a,b,c,o,(aa,bb,cc))
            assert entered.game_mode_info.game_mode==pb.EMultiplayerPlayMode_Collapse
            assert entered.game_mode_info.gameplay_id in (10060101,10060102)
            assert not entered.room_info.HasField("magic_platform")
            assert call(o,"CollapseFail").status==pb.StatusCode_PLAYER_NOT_IN_MP_ROOM
            with patch("private_mp_rooms.millis",return_value=started+10000):
                ok(b,"CollapseFail")
                ok(b,"CollapseFail")
                assert [e.player_id for e in history(a,"CollapseFailNotice")]==[bb]
                assert not history(o,"CollapseFailNotice")
            with patch("private_mp_rooms.millis",return_value=started+60000):
                ok(c,"PlayerPing")
                settled=history(a,"MPPlayRoomSettlementNotice")[-1]
                assert settled.gameplay_id==entered.game_mode_info.gameplay_id and not settled.rewards
                assert {r.player_id:r.count for r in settled.rank.collapse_object}=={aa:1,bb:0,cc:1}
                assert call(c,"CollapseFail").status==pb.StatusCode_MP_NOT_STARTING
            for sock in (a,b,c):ok(sock,"MPPlayRoomExit")
            ok(a,"ChangeSceneChannel",scene_id=9999,channel_label=2)
            assert rooms.beacon_for(team) is None
            assert call(a,"MPBeaconAction",action=3).status==pb.StatusCode_MP_BEACON_NOT_EXIST
            assert ok(b,"MPTeamInfo").team_detail.base.team_id==team

            for member in (b,c):
                ok(member,"ChangeSceneChannel",scene_id=9999,channel_label=2)
            ok(o,"ChangeSceneChannel",scene_id=9999,channel_label=1)
            team,_,_=open_course(a,b,c,o,(aa,bb,cc))
            ok(c,"MPPlayRoomExit")
            assert call(c,"MPPlayRoomReady",ready=True).status==pb.StatusCode_PLAYER_NOT_IN_MP_ROOM
            assert ok(o,"SceneTransmit",player_id=cc).channel_id==2
            with host.lock:
                assert set(rooms.round_for(team)["active"])=={aa,bb}
            disconnect(b,bb)
            b,rejoined=connect(stack,1)
            assert rejoined==bb and ok(o,"SceneTransmit",player_id=bb).channel_id==1
            assert call(b,"MPPlayRoomReady",ready=True).status==pb.StatusCode_PLAYER_NOT_IN_MP_ROOM
            with host.lock:
                assert set(rooms.round_for(team)["active"])=={aa}
    finally:
        host.stop()
    print("PASS native beacon pickup, placement, scene snapshots, owner-ID joins, withdrawal, stale actions, channel isolation and team courses.")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as t:
        run(Path(t),p.parse_args().resources)
