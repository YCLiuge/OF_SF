"""Native chair occupancy during home scene entry, conflicts and reconnection."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from test_game_realm import login, join_after_intro, next_msg
from test_native_gacha import call as request
from test_native_gacha_atomicity import balance, set_balance
from utils import db


def check_held(game, holder, uid, peer, rider, outsider):
    chair, block = 5043910, 5040006

    def switch(sock, channel, packet):
        rsp = request(sock, "ChangeSceneChannel", packet, scene_id=9999, channel_label=channel)
        assert rsp.status == pb.StatusCode_OK
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice).data

    def sit(sock, packet, handle, index=0):
        return request(sock, "SceneSitChair", packet, chair_id=handle, seat_id=index, is_sit=True)

    def stand_events(sock):
        ping = pb.PlayerPingReq(client_time_ms=5361)
        sock.sendall(encode(MsgId.PlayerPingReq, ping.SerializeToString(), 112))
        cleared = []
        for _ in range(256):
            header, raw = receive(sock)
            if header.msg_id == MsgId.PlayerPingRsp and header.packet_id == 112:
                return cleared
            if header.msg_id == MsgId.SceneSitChairRsp and header.packet_id == 0:
                notice = pb.SceneSitChairRsp.FromString(raw)
                if notice.status == pb.StatusCode_OK and not notice.is_sit:
                    cleared.append((notice.player_id, notice.chair_id, notice.seat_id))
        raise AssertionError("Missing ping after chair event")

    def take(template, packet):
        rsp = request(holder, "HandingFurniture", packet, item_id=template)
        assert rsp.status == pb.StatusCode_OK and rsp.furniture_id > 0
        assert balance(uid, template) == 0
        return rsp.furniture_id

    def place(sock, packet, instance):
        return request(sock, "PlaceFurniture", packet, furniture_id=instance, furniture_item_id=chair,
                       pos={"x":12, "z":32}, rot={"y":75}, layer_num=1)

    with game.lock, db.conn:
        set_balance(uid, chair, 1)
        set_balance(uid, block, 1)
    switch(holder, uid, 113)
    switch(peer, uid, 113)
    furnishing = take(block, 114)
    assert sit(holder, 115, -furnishing).status == pb.StatusCode_BAD_REQ
    assert request(holder, "TakeOutHandingFurniture", 116, furniture_id=furnishing).status == pb.StatusCode_OK
    assert balance(uid, block) == 1

    furnishing = take(chair, 117)
    secondary = furnishing * 100 + 1
    animation = {"id": 7001, "value1": furnishing, "value2": chair}
    assert request(holder, "SceneInterActionPlayStatus", 117, push_type=pb.AddKeepingStatus,
                   action_status=animation).status == pb.StatusCode_OK
    notice = next_msg(peer, MsgId.SceneInterActionPlayStatusNotice, pb.SceneInterActionPlayStatusNotice)
    assert notice.player_id == uid and notice.action_status.value1 == furnishing
    assert sit(outsider, 117, -furnishing).status == pb.StatusCode_BAD_REQ
    assert sit(holder, 118, -furnishing, 0).status == pb.StatusCode_OK
    assert sit(peer, 118, furnishing, 0).status == pb.StatusCode_ChairSeatTaken
    assert sit(peer, 119, secondary, 0).status == pb.StatusCode_OK
    seen = switch(outsider, uid, 120)
    assert furnishing not in seen.scene_garden_data.garden_furniture_info_map
    held = seen.scene_garden_data.player_handing_furniture_info_map[furnishing]
    assert held.player_id == uid and held.furniture_info.furniture_item_id == chair
    assert {(s.player_id, s.chair_id) for s in seen.chair_info_list} >= {(uid, -furnishing), (rider, secondary)}
    assert place(peer, 120, furnishing).status == pb.StatusCode_FURNITURE_OCCUPY
    put = request(holder, "TakeOutHandingFurniture", 121, furniture_id=furnishing)
    assert put.status == pb.StatusCode_OK
    assert request(holder, "TakeOutHandingFurniture", 121, furniture_id=furnishing).status == pb.StatusCode_FURNITURE_NOT_EXIST
    assert balance(uid, chair) == 1
    assert stand_events(peer) == [(uid, -furnishing, 0), (rider, secondary, 0)]
    assert sit(peer, 122, secondary).status == pb.StatusCode_BAD_REQ

    furnishing = take(chair, 123)
    assert sit(peer, 123, -furnishing).status == pb.StatusCode_OK
    placed = place(holder, 124, furnishing)
    assert placed.status == pb.StatusCode_OK and placed.furniture_details_info.furniture_id == furnishing
    assert stand_events(peer) == [(rider, -furnishing, 0)] and balance(uid, chair) == 0
    assert sit(peer, 125, -furnishing).status == pb.StatusCode_OK
    assert request(holder, "TakeOutFurniture", 125, furniture_id=furnishing).status == pb.StatusCode_OK
    assert stand_events(peer) == [(rider, -furnishing, 0)]
    assert sit(peer, 126, -furnishing).status == pb.StatusCode_OK
    switch(holder, 1, 126)
    assert balance(uid, chair) == 1 and stand_events(peer) == [(rider, -furnishing, 0)]
    assert request(holder, "TakeOutHandingFurniture", 127, furniture_id=furnishing).status == pb.StatusCode_OK
    assert balance(uid, chair) == 1

    switch(holder, uid, 128)
    furnishing = take(chair, 129)
    assert sit(peer, 129, -furnishing).status == pb.StatusCode_OK
    holder.close()
    stand = next_msg(peer, MsgId.SceneSitChairRsp, pb.SceneSitChairRsp)
    assert not stand.is_sit and stand.chair_id == -furnishing and stand.player_id == rider
    assert sit(peer, 130, -furnishing).status == pb.StatusCode_BAD_REQ


def run(root,resources):
    ids=LocalIdentity(root/"identity.sqlite3")
    one,two=ids.create_profile("座位一"),ids.create_profile("座位二")
    game=LocalGameService(ids,root,resources,port=0)
    def open_world(profile):
        c,_,pid=login(game.port,ids.issue_ticket(*profile))
        _,scene=join_after_intro(c)
        seats=[(s.chair_id,s.seat_id,s.player_id) for s in scene.data.chair_info_list]
        assert scene.data.scene_id==9999
        return c,pid,seats
    def sit(c,seat,slot,take):
        req=pb.SceneSitChairReq(chair_id=seat,seat_id=slot,is_sit=take)
        c.sendall(encode(MsgId.SceneSitChairReq,req.SerializeToString(),33))
        for _ in range(150):
            h,b=receive(c)
            if h.msg_id==MsgId.SceneSitChairRsp and h.packet_id==33:
                return pb.SceneSitChairRsp.FromString(b).status
        raise AssertionError("No reply for chair request")
    game.start()
    try:
        c,pid,empty=open_world(one)
        assert not empty
        with c:
            assert sit(c,0,0,True)==pb.StatusCode_BAD_REQ
            assert sit(c,58,3,True)==pb.StatusCode_BAD_REQ
            assert sit(c,58,2,True)==pb.StatusCode_OK
            peer,_,occupied=open_world(two)
            with peer:
                assert occupied==[(58,2,pid)]
                assert sit(peer,58,2,True)==pb.StatusCode_ChairSeatTaken
                assert sit(c,58,2,False)==pb.StatusCode_OK
                assert sit(peer,58,2,True)==pb.StatusCode_OK
        # Reconnect to the private realm and verify disconnected occupants were cleared.
        q,_,empty=open_world(two)
        with q:
            assert not empty
            assert sit(q,58,2,True)==pb.StatusCode_OK
        from test_observed_initialization import call
        c,uid,_=open_world(one)
        peer,rider,_=open_world(two)
        third=ids.create_profile("座位三")
        chair=100_000_000_000+uid*1000+22
        with c,peer:
            assert sit(peer,chair,0,True)==pb.StatusCode_PlayerChairRemoved
            for template in (4645001,4645004):
                preset=pb.OutfitPreset(preset_index=0,pend_pelvis=template)
                assert call(c,"OutfitPresetUpdate",char_id=101001,preset=preset).status==pb.StatusCode_OK
                assert sit(peer,chair,1,True)==pb.StatusCode_BAD_REQ
                assert sit(peer,chair,0,True)==pb.StatusCode_OK
                other,_,seen=open_world(third)
                with other:
                    assert (chair,0,rider) in seen
                    assert sit(other,chair,0,True)==pb.StatusCode_ChairSeatTaken
                assert sit(peer,chair,0,False)==pb.StatusCode_OK
                assert sit(peer,chair,0,True)==pb.StatusCode_OK
                preset.ClearField("pend_pelvis")
                assert call(c,"OutfitPresetUpdate",char_id=101001,preset=preset).status==pb.StatusCode_OK
                assert sit(peer,chair,0,False)==pb.StatusCode_PlayerChairRemoved
            observer,_,_=open_world(third)
            with observer:
                check_held(game, c, uid, peer, rider, observer)
            returned,_,_=open_world(one)
            with returned:
                assert balance(uid, 5043910) == 1
    finally:
        game.stop()
    print("PASS native fixed, wearable, placed and held chair seats, room isolation, placement, return and reconnection.")

if __name__=="__main__":
    args=argparse.ArgumentParser()
    args.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as state:
        run(Path(state),args.parse_args().resources)
