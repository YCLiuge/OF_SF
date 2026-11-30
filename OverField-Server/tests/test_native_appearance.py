"""Switch and hide native outfits while retaining independently equipped appearance."""
import argparse
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService,MsgId,pb
from local_game_wire import encode
from local_identity import LocalIdentity
from test_game_realm import join,login,next_msg
from test_native_events import rpc, NOTICES
from test_observed_initialization import call
from utils import db
from utils.pb_create import make_item


def bench_arrivals(game, identity, profiles, expected, custom_uid, custom_preset):
    def look(player):
        actor = player.team.char1
        return actor.char_id, actor.outfit_preset.hair, actor.outfit_preset.clothes

    def update(frames, uid, change):
        player, = [action.player for frame in frames if isinstance(frame, pb.ServerSceneSyncDataNotice)
                   for entry in frame.data if entry.player_id == uid for action in entry.server_data
                   if action.action_type == change]
        assert player.player_id == uid
        return player

    for order in ((0, 1), (1, 0)):
        with ExitStack() as stack:
            clients = []
            for seat, profile in enumerate(order):
                sock, _, uid = login(game.port, identity.issue_ticket(*profiles[profile]))
                stack.enter_context(sock)
                clients.append((sock, uid))
                main, scene = join(sock)
                assert scene.data.scene_id == 9999
                assert {p.player_id: look(p) for p in scene.data.players} == {
                    player_id: expected[player_id] for _, player_id in clients}
                actor, hair, clothes = expected[uid]
                char = next(c for c in main.characters if c.character_id == actor)
                preset = char.outfit_presets[char.in_use_outfit_preset_index]
                assert (preset.hair, preset.clothes) == (hair, clothes)
                if seat:
                    first, first_uid = clients[0]
                    assert any((c.player_id, c.chair_id, c.seat_id) == (first_uid, 58, 0)
                               for c in scene.data.chair_info_list)
                    _, frames = rpc(first, "PlayerPing", 42)
                    assert look(update(frames, uid, pb.SceneActionType_ENTER)) == expected[uid]
                assert call(sock, "SceneSitChair", chair_id=58, seat_id=seat, is_sit=True).status == pb.StatusCode_OK

            for i, (sock, uid) in enumerate(clients):
                flags = pb.OutfitHideInfo(hide_orn=order[0] == 0, hide_braid=order[0] == 1)
                reply, own = rpc(sock, "OutfitHideSwitch", 43, char_id=expected[uid][0], hide_info=flags)
                assert reply.status == pb.StatusCode_OK
                _, observed = rpc(clients[1-i][0], "PlayerPing", 44)
                for frames in (own, observed):
                    wearer = update(frames, uid, pb.SceneActionType_UPDATE_FASHION)
                    assert look(wearer) == expected[uid] and wearer.team.char1.outfit_preset.hide_info == flags

            if order == (1, 0):
                sock, uid = clients[1]
                assert uid == custom_uid
                empty = pb.OutfitPreset()
                empty.CopyFrom(custom_preset)
                empty.hair = empty.clothes = 0
                reply, own = rpc(sock, "OutfitPresetUpdate", 45, char_id=expected[uid][0], preset=empty)
                assert reply.status == pb.StatusCode_OK
                _, observed = rpc(clients[0][0], "PlayerPing", 46)
                for frames in (own, observed):
                    assert look(update(frames, uid, pb.SceneActionType_UPDATE_FASHION)) == (expected[uid][0], 0, 0)


def run(root,resources):
    identity=LocalIdentity(root/"identity.sqlite3")
    profiles=[identity.create_profile(n) for n in ("时装甲","时装乙")]
    game=LocalGameService(identity,root,resources,port=0)
    NOTICES[MsgId.ServerSceneSyncDataNotice] = pb.ServerSceneSyncDataNotice
    def connect(index):
        sock,_,pid=login(game.port,identity.issue_ticket(*profiles[index]))
        main,_=join(sock)
        return sock,pid,main
    game.start()
    try:
        a,owner,initial=connect(0)
        b,_,peer_initial=connect(1)
        with a,b:
            original=next(c for c in initial.characters if c.character_id==101001)
            peer_original=next(c for c in peer_initial.characters if c.character_id==101001)
            with game.lock,db.conn:
                for key in (5001,7101,7201):
                    item=make_item(key,1,owner)
                    db.set_item_detail(owner,item.SerializeToString(),key)
                rod=make_item(1006002,1,owner)
                rod_id=rod.main_item.weapon.instance_id
                db.set_item_detail(owner,rod.SerializeToString(),instance_id=rod_id)
            gear=pb.CharacterAppearance()
            gear.CopyFrom(original.character_appearance)
            gear.badge=5001
            gear.fishing_rod_instance_id=rod_id
            equipped=call(a,"UpdateCharacterAppearance",char_id=101001,appearance=gear)
            assert equipped.status==pb.StatusCode_OK and equipped.appearance==gear
            app=pb.PlayerAppearance(avatar_frame=7201,pendant=7101)
            profile=call(a,"UpdatePlayerAppearance",appearance=app)
            assert profile.status==pb.StatusCode_OK and profile.appearance==app
            move=pb.PlayerSceneRecordReq()
            record=move.data.char_recorder_data_lst.add(char_id=101001)
            record.pos.CopyFrom(pb.Vector3(x=9143,y=810,z=-14732))
            record.rot.CopyFrom(pb.Vector3(y=3902))
            a.sendall(encode(MsgId.PlayerSceneRecordReq,move.SerializeToString(),15))
            next_msg(a,MsgId.PlayerSceneSyncDataNotice,pb.PlayerSceneSyncDataNotice)
            preset=pb.OutfitPreset()
            preset.CopyFrom(original.outfit_presets[1])
            preset.clothes=4011023
            preset.pend_top,preset.pend_chest,preset.pend_pelvis=4200744,4012014,4200634
            preset.pend_up_face,preset.pend_down_face=4011044,4200045
            preset.pend_left_foot,preset.pend_right_foot=4200036,4200037
            saved=call(a,"OutfitPresetUpdate",char_id=101001,preset=preset)
            assert saved.status==pb.StatusCode_OK and saved.char_id==101001 and saved.preset==preset
            rpc(b,"PlayerPing",16)
            switched,own_frames=rpc(a,"OutfitPresetSwitch",17,char_id=101001,use_preset_index=1)
            assert switched.status==pb.StatusCode_OK and switched.use_preset_index==1
            _,peer_frames=rpc(b,"PlayerPing",18)
            for frames in (own_frames,peer_frames):
                actor, = [
                    action.player for frame in frames if isinstance(frame,pb.ServerSceneSyncDataNotice)
                    for entry in frame.data if entry.player_id==owner
                    for action in entry.server_data if action.action_type==pb.SceneActionType_UPDATE_FASHION
                ]
                wearer=actor.team.char1
                assert actor.avatar_frame==app.avatar_frame and wearer.character_appearance==gear
                assert wearer.outfit_preset.clothes==preset.clothes
                assert wearer.pos==record.pos and wearer.rot==record.rot
            hide=pb.OutfitHideInfo(hide_orn=True,hide_braid=True)
            assert call(a,"OutfitHideSwitch",char_id=101001,hide_info=hide).status==pb.StatusCode_OK
            # A peer receives the equipped template, selected dye and current hide switches.
            for _ in range(8):
                sync=next_msg(b,MsgId.ServerSceneSyncDataNotice,pb.ServerSceneSyncDataNotice)
                scene=[rec.player.team.char1 for p in sync.data if p.player_id==owner
                       for rec in p.server_data if rec.action_type==pb.SceneActionType_UPDATE_FASHION]
                assert all(char.pos==record.pos and char.rot==record.rot for char in scene)
                if any(char.outfit_preset.clothes==4011023 and char.outfit_preset.hide_info==hide
                       and char.outfit_preset.pend_right_foot==4200037 for char in scene):break
            else:raise AssertionError("Other player did not see equipped clothes and switches")
            for bad in (dict(clothes=500),dict(preset_index=99),dict(hair=4011023),
                        dict(hair=4011022),dict(clothes_dye_scheme_index=99)):
                invalid=pb.OutfitPreset()
                invalid.CopyFrom(preset)
                for k,v in bad.items():setattr(invalid,k,v)
                assert call(a,"OutfitPresetUpdate",char_id=101001,preset=invalid).status!=pb.StatusCode_OK,bad
            assert call(a,"OutfitPresetSwitch",char_id=0,use_preset_index=0).status!=pb.StatusCode_OK
            assert call(a,"OutfitPresetSwitch",char_id=101001,use_preset_index=20).status!=pb.StatusCode_OK
            assert call(a,"ChangeSign",sign="在罗塔花园等你").sign=="在罗塔花园等你"
            assert call(a,"ChangeSign",sign="甲"*61).status!=pb.StatusCode_OK
            assert 41101 in call(a,"UnlockHeadList").heads
            assert call(a,"ChangeHead",head=41101).status==pb.StatusCode_OK
            assert call(a,"ChangeHead",head=0xffffffff).status!=pb.StatusCode_OK
            assert call(a,"ChangePhoneBackground",phone_background=8001).status!=pb.StatusCode_OK
            assert call(a,"ChangePhoneCase",phone_case=7001).status!=pb.StatusCode_OK
            with game.lock,db.conn:
                for key in (7001,8001):
                    d=make_item(key,1,owner)
                    db.set_item_detail(owner,d.SerializeToString(),key)
            assert call(a,"ChangePhoneBackground",phone_background=8001).status==pb.StatusCode_OK
            assert call(a,"ChangePhoneCase",phone_case=7001).status==pb.StatusCode_OK
            assert call(b,"UpdatePlayerAppearance",appearance=app).status!=pb.StatusCode_OK
            assert call(b,"ChangePhoneCase",phone_case=7001).status!=pb.StatusCode_OK
            # Both players visit the same solo dungeon template from the same channel.
            # A's phone update must reach its owner only, before the success reply.
            for sock in (a,b):
                assert call(sock,"DungeonEnter",dungeon_id=11101,char1=101001).status==pb.StatusCode_OK
            rpc(b,"PlayerPing",30)
            reply, frames = rpc(a,"ChangePhoneCase",31,phone_case=7001)
            def saw_phone_update(frames):
                return any(isinstance(frame,pb.ServerSceneSyncDataNotice) and
                           any(action.action_type==pb.SceneActionType_UPDATE_PHONE_CASE
                               for entry in frame.data for action in entry.server_data) for frame in frames)
            assert reply.status==pb.StatusCode_OK and saw_phone_update(frames)
            assert not saw_phone_update(rpc(b,"PlayerPing",32)[1])
    finally:game.stop()
    game.start()
    try:
        a,_,main=connect(0)
        b,legacy_uid,untouched=connect(1)
        with a,b:
            char=next(c for c in main.characters if c.character_id==101001)
            assert char.in_use_outfit_preset_index==1 and char.character_appearance==gear
            worn=char.outfit_presets[char.in_use_outfit_preset_index]
            assert worn.clothes==4011023 and worn.outfit_hide_info==hide
            assert (worn.pend_top,worn.pend_chest,worn.pend_pelvis,worn.pend_up_face,
                    worn.pend_down_face,worn.pend_left_foot,worn.pend_right_foot)==(
                        4200744,4012014,4200634,4011044,4200045,4200036,4200037)
            assert (main.sign,main.phone_background,main.phone_case)==("在罗塔花园等你",8001,7001)
            assert main.appearance==app
            assert untouched.sign=="" and not untouched.appearance.avatar_frame and untouched.phone_case==0
            peer_char=next(c for c in untouched.characters if c.character_id==101001)
            assert peer_char.in_use_outfit_preset_index==0
            assert peer_char.character_appearance==peer_original.character_appearance
            # Prepare the legacy actor and a normal actor wearing another character's clothes.
            actor_id=101003
            with game.lock,db.conn:
                if not db.get_characters(legacy_uid,actor_id):
                    db.add_character(legacy_uid,actor_id)
                row=db.get_characters(legacy_uid,actor_id)[0]
                default=pb.Character.FromString(row).outfit_presets[0]
                assert default.hair and default.clothes
                db.conn.executemany("DELETE FROM items WHERE player_id=? AND item_id=?",
                                    [(legacy_uid,default.hair),(legacy_uid,default.clothes)])
            assert call(b,"UpdateTeam",char1=actor_id).status==pb.StatusCode_OK
            for sock in (a,b):
                assert call(sock,"ChangeSceneChannel",scene_id=9999).status==pb.StatusCode_OK
                next_msg(sock,MsgId.SceneDataNotice,pb.SceneDataNotice)
        expected={owner:(101001,worn.hair,worn.clothes),legacy_uid:(actor_id,default.hair,default.clothes)}
        bench_arrivals(game,identity,profiles,expected,owner,worn)
    finally:game.stop()
    print("PASS native outfit switch preserves equipped appearance for owner, peer and relog, including seated peers joining in either order, custom clothes and empty slots.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",required=True,type=Path)
    with TemporaryDirectory() as temp:
        run(Path(temp),parser.parse_args().resources)
