"""Native social travel resolves the current channel and rechecks home access on entry."""
import argparse
from contextlib import ExitStack
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login, next_msg
from test_native_gacha import call


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    host = LocalGameService(identity, root, resources, port=0)
    seq = count(30)

    def request(who, name, **fields):
        return call(who, name, next(seq), **fields)

    def change(who, channel, scene=9999, **fields):
        result = request(who, "ChangeSceneChannel", scene_id=scene, channel_label=channel, **fields)
        if result.status == pb.StatusCode_OK:
            return result, next_msg(who, MsgId.SceneDataNotice, pb.SceneDataNotice).data
        return result, None

    def switch(who, channel):
        return change(who, channel)[0].status

    def denied(reply, status):
        assert reply.status == status and not reply.scene_id and not reply.channel_id
        assert not getattr(reply, "channel_label", 0)

    host.start()
    try:
        with ExitStack() as clients:
            def player(name):
                profile = identity.create_profile(name)
                sock, _, pid = login(host.port, identity.issue_ticket(*profile))
                clients.enter_context(sock)
                join_after_intro(sock)
                return sock, pid

            a, visitor = player("旅行甲")
            b, owner = player("旅行乙")
            def friend():
                return request(a, "TransmitScene", friend_id=owner)
            def locate():
                return request(a, "SceneTransmit", player_id=owner)

            denied(friend(), pb.StatusCode_FRIEND_NOT_EXIST)
            assert switch(b, 2) == pb.StatusCode_OK
            found = locate()
            assert (found.status, found.scene_id, found.channel_id, found.channel_label) == (pb.StatusCode_OK, 9999, 2, 2)
            movement = pb.PlayerSceneRecordReq()
            leader = movement.data.char_recorder_data_lst.add(char_id=101001)
            leader.pos.x, leader.pos.y, leader.pos.z = 123, 456, 789
            b.sendall(encode(MsgId.PlayerSceneRecordReq, movement.SerializeToString(), next(seq)))
            request(b, "PlayerPing")  # Wait until this pose is visible to an arriving player.
            entered, room = change(a, 0, 0, target_player_label=owner)
            assert (entered.status, entered.target_player_id, room.scene_id, room.channel_id) == (pb.StatusCode_OK, owner, 9999, 2)
            assert next(p.team.char1.pos for p in room.players if p.player_id == owner) == leader.pos
            assert change(a, 0, 0)[0].status == pb.StatusCode_BAD_REQ
            assert request(a, "FriendAdd", player_id=owner).status == pb.StatusCode_OK
            assert request(b, "FriendHandle", player_id=visitor, is_agree=True).status == pb.StatusCode_OK
            assert change(a, 1, 1)[0].status == pb.StatusCode_OK
            plaza = friend()
            assert (plaza.status, plaza.scene_id, plaza.channel_id) == (pb.StatusCode_OK, 9999, 2)
            entered, room = change(a, plaza.channel_id, plaza.scene_id, target_player_label=owner, not_in_scene=True)
            assert (entered.status, entered.target_player_id, room.scene_id, room.channel_id) == (pb.StatusCode_OK, owner, 9999, 2)
            assert owner in {p.player_id for p in room.players}
            assert change(b, 3, 1)[0].status == pb.StatusCode_OK
            stale, room = change(a, plaza.channel_id, plaza.scene_id, target_player_label=owner)
            assert stale.status == pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL and room is None
            field = friend()
            assert (field.status, field.scene_id, field.channel_id) == (pb.StatusCode_OK, 1, 3)
            assert (locate().scene_id, locate().channel_label) == (1, 3)
            followed, room = change(a, 0, 0, target_player_label=owner)
            assert followed.status == pb.StatusCode_OK and followed.target_player_id == owner
            assert (room.scene_id, room.channel_id) == (1, 3)
            assert owner in {p.player_id for p in room.players}
            assert switch(b, owner) == pb.StatusCode_OK
            assert request(b, "SwitchGardenStatus", is_open=True).status == pb.StatusCode_OK
            result = friend()
            assert (result.status, result.scene_id, result.channel_id) == (pb.StatusCode_OK, 9999, owner)
            assert request(b, "SwitchGardenStatus", is_open=False).status == pb.StatusCode_OK
            assert switch(a, result.channel_id) == pb.StatusCode_SCENE_CHANNEL_PRIVATE
            denied(friend(), pb.StatusCode_SCENE_CHANNEL_PRIVATE)
            denied(locate(), pb.StatusCode_SCENE_CHANNEL_PRIVATE)
            denied(change(a, 0, 0, target_player_label=owner)[0], pb.StatusCode_SCENE_CHANNEL_PRIVATE)
            assert request(b, "SwitchGardenStatus", is_open=True).status == pb.StatusCode_OK
            assert switch(a, friend().channel_id) == pb.StatusCode_OK
            assert request(b, "DungeonEnter", dungeon_id=11101, char1=101001).status == pb.StatusCode_OK
            denied(locate(), pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL)
            denied(change(a, 0, 0, target_player_label=owner)[0], pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL)
            denied(request(b, "SceneTransmit", player_id=visitor), pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL)
            assert request(b, "DungeonExit").status == pb.StatusCode_OK
            assert request(b, "FriendBlack", player_id=visitor).status == pb.StatusCode_OK
            denied(friend(), pb.StatusCode_FRIEND_BLACK)
            denied(locate(), pb.StatusCode_FRIEND_BLACK)
            denied(change(a, 0, 0, target_player_label=owner)[0], pb.StatusCode_FRIEND_BLACK)
            assert request(b, "FriendBlack", player_id=visitor, is_remove=True).status == pb.StatusCode_OK
        host.stop()
        host.start()
        with player_after_restart(identity, host) as c:
            join_after_intro(c)
            denied(request(c, "SceneTransmit", player_id=owner), pb.StatusCode_PLAYER_NOT_FOUND)
            denied(change(c, 0, 0, target_player_label=owner)[0], pb.StatusCode_PLAYER_NOT_FOUND)
    finally:
        host.stop()
    print("PASS both directions of cross-map friend travel, stale location, private home, dungeon, block and offline rules.")


def player_after_restart(identity, host):
    profile = identity.create_profile("旅行丙")
    sock, _, _ = login(host.port, identity.issue_ticket(*profile))
    return sock


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as temp:
        run(Path(temp), ap.parse_args().resources)
