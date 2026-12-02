"""World chair occupancy. Each native ChairInfo describes one occupied seat."""
from proto import net_pb2 as pb
from network.msg_id import MsgId
from server import scene_data
from utils.res_loader import res
from private_furniture_chairs import resolve
from private_vehicle_seats import available, world, would_loop
from realm_uids import from_wire_uid, public_uid, wire_uid

# FashionChair.SetPlayerId and the two national pelvis prefabs (avatarType=22).
FASHION_BASE = 100_000_000_000
PELVIS_SLOT = 22


def fashion_id(owner):
    return FASHION_BASE + wire_uid(owner.player_id) * 1000 + PELVIS_SLOT


def fashion_owner_uid(chair):
    uid, slot = divmod(chair - FASHION_BASE, 1000)
    return uid if 0 < uid <= 0xffffffff and slot == PELVIS_SLOT else 0


def wearable(owner):
    item = owner.scene_player.team.char1.outfit_preset.pend_pelvis
    return item if res.index("Fashion", "fashion_info").get(item, {}).get("is_can_sit") else 0


def notify_fashion(rider, owner, room, sitting, exclude):
    notice = pb.SceneSitChairRsp(status=pb.StatusCode_OK, player_id=rider.player_id,
                                 chair_id=fashion_id(owner), is_sit=sitting)
    for peer in rider.social_rooms.get(room, ()):
        if peer is not exclude and available(peer) and world(peer) == room:
            peer.send(MsgId.SceneSitChairRsp, notice, 0)


def release_fashion(rider, exclude=None):
    state = rider.fashion_seat
    if not state:
        return
    owner, room, _ = state
    rider.fashion_seat = owner.fashion_rider = rider.home_seat = None
    notify_fashion(rider, owner, room, False, exclude)


def depart_fashion(session):
    if session.fashion_seat:
        release_fashion(session)
    if session.fashion_rider:
        release_fashion(session.fashion_rider)


def refresh_fashion(owner):
    rider = owner.fashion_rider
    if rider and wearable(owner) != rider.fashion_seat[2]:
        release_fashion(rider)


def occupy_fashion(rider, owner, item):
    room = world(rider)
    rider.fashion_seat = owner, room, item
    rider.home_seat = fashion_id(owner), 0
    owner.fashion_rider = rider
    notify_fashion(rider, owner, room, True, rider)


def sit_fashion(rider, req, owner_uid):
    state = rider.fashion_seat
    if not req.is_sit:
        if not state or req.chair_id != fashion_id(state[0]):
            return pb.StatusCode_PlayerChairRemoved
        rider.commit_callbacks.append((release_fashion, (rider, rider)))
        return pb.StatusCode_OK
    if not available(rider) or req.seat_id != 0:
        return pb.StatusCode_BAD_REQ
    if rider.home_seat and rider.home_seat != (req.chair_id, 0):
        return pb.StatusCode_PlayerSitOtherChair
    owner = scene_data.online_session(from_wire_uid(owner_uid))
    if owner is None or not available(owner) or world(owner) != world(rider):
        return pb.StatusCode_PlayerChairRemoved
    item = wearable(owner)
    if not item:
        return pb.StatusCode_PlayerChairRemoved
    if owner.fashion_rider is rider:
        return pb.StatusCode_OK
    if owner.fashion_rider:
        return pb.StatusCode_ChairSeatTaken
    if would_loop(rider, owner):
        return pb.StatusCode_CHAIR_LOOP
    rider.commit_callbacks.append((occupy_fashion, (rider, owner, item)))
    return pb.StatusCode_OK


def fill(session, scene):
    if session.dungeon[0] or getattr(session, "mp_room_team", 0):
        return
    room = world(session)
    members = dict.fromkeys(peer for peer in scene_data.room_members(session) if available(peer))
    home = scene.scene_id == res["HomeChairSeats"]["scene"]
    # Emit the support before its passenger regardless of login order. During a
    # channel switch the moving session can still have links in its previous room.
    for base in members:
        seat = base.fashion_seat
        if seat and seat[1] == room and seat[0] in members:
            continue
        if home and not seat and base.home_seat:
            chair, index = base.home_seat
            scene.chair_info_list.add(chair_id=chair, seat_id=index, player_id=base.player_id)
        owner = base
        while (rider := owner.fashion_rider) in members and rider.fashion_seat[1] == room:
            scene.chair_info_list.add(chair_id=fashion_id(owner), player_id=rider.player_id)
            owner = rider


def sit(session, req, rsp):
    if req.is_sit and getattr(session, "vehicle_seat", None):
        return pb.StatusCode_PlayerSitOtherChair
    owner_uid = fashion_owner_uid(req.chair_id)
    if owner_uid:
        return sit_fashion(session, req, owner_uid)
    if session.fashion_seat:
        return pb.StatusCode_PlayerSitOtherChair
    cfg = res["HomeChairSeats"]
    if session.scene_id != cfg["scene"] or session.dungeon[0]:
        return pb.StatusCode_OK  # Preserve the existing acknowledgement for other maps.
    if getattr(session, "mp_room_team", 0):
        return pb.StatusCode_BAD_REQ
    peers = [peer for peer in scene_data.room_members(session) if not getattr(peer, "mp_room_team", 0)]
    handle = req.chair_id
    count = cfg["seats"].get(str(handle))
    if count is None:
        from private_garden_residents import occupant
        placed = resolve(session.scene_id, session.channel_id, handle,
                         held_by={peer.player_id for peer in peers})
        if not placed or not 0 <= req.seat_id < placed.count:
            return pb.StatusCode_BAD_REQ
        if (req.is_sit and session.channel_id == public_uid(placed.owner)
                and occupant(placed.owner, placed.instance, placed.first_seat + req.seat_id)):
            return pb.StatusCode_ChairSeatTaken
        handle, count = placed.handle, placed.count
    if not 0 <= req.seat_id < count:
        return pb.StatusCode_BAD_REQ
    seat = (handle, req.seat_id)
    rsp.chair_id = handle
    if req.is_sit:
        if session.home_seat is not None and session.home_seat != seat:
            return pb.StatusCode_PlayerSitOtherChair
        if any(s is not session and s.home_seat == seat for s in peers):
            return pb.StatusCode_ChairSeatTaken
        session.commit_callbacks.append((setattr, (session, "home_seat", seat)))
    else:
        if session.home_seat is not None and session.home_seat != seat:
            return pb.StatusCode_BAD_REQ
        session.commit_callbacks.append((setattr, (session, "home_seat", None)))
    rsp.status = pb.StatusCode_OK
    for other in peers:
        if other is not session:
            other.send(MsgId.SceneSitChairRsp, rsp, 0)
    return rsp.status
