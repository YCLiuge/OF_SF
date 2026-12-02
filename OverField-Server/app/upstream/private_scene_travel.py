"""Resolve native social travel against the player's current shared scene or home."""
from private_channels import HOME, room_status
from private_friends import state
from proto import net_pb2 as pb
from realm_uids import INVALID, local_uid, wire_channel_id
from server.scene_data import online_session
from utils.res_loader import res


def _route(session, other, *, require_friend=False):
    if other == session.player_id or not other:
        return None, pb.StatusCode_BAD_REQ
    if session.dungeon[0]:
        return None, pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL
    relation = state(session.player_id, other)
    reverse = state(other, session.player_id)
    if pb.FriendStatus_BLACK in (relation, reverse):
        return None, pb.StatusCode_FRIEND_BLACK
    if require_friend and (relation, reverse) != (pb.FriendStatus_FRIEND, pb.FriendStatus_FRIEND):
        return None, pb.StatusCode_FRIEND_NOT_EXIST
    target = online_session(other)
    if target is None:
        return None, pb.StatusCode_PLAYER_NOT_FOUND
    scene, channel = target.scene_id, target.channel_id
    if (target.dungeon[0] or getattr(target, "mp_room_team", 0) or scene not in session.valid_scenes
            or scene == 100 or (scene != HOME and res.index("Scene", "scene").get(scene, {}).get("new_scene_type") != 1)):
        return None, pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL
    return (scene, channel), room_status(session, scene, channel)


def follow_channel(session, request):
    other = local_uid(request.target_player_label)
    if other == INVALID:
        return None, pb.StatusCode_SCENE_CHANNEL_NOT_EXIST
    route, status = _route(session, other)
    if status != pb.StatusCode_OK:
        return None, status
    scene, channel = route
    if request.scene_id not in (0, scene) or request.channel_label not in (0, channel, wire_channel_id(channel)):
        return None, pb.StatusCode_CANT_JOIN_PLAYER_CURRENT_SCENE_CHANNEL
    return route, pb.StatusCode_OK


def destination(session, other, reply, *, require_friend):
    route, status = _route(session, other, require_friend=require_friend)
    if status == pb.StatusCode_OK:
        reply.scene_id, reply.channel_id = route
        if not require_friend:
            reply.channel_label = reply.channel_id
    return status


def visit_friend(session, request, reply):
    return destination(session, request.friend_id, reply, require_friend=True)


def visit_player(session, request, reply):
    return destination(session, request.player_id, reply, require_friend=False)
