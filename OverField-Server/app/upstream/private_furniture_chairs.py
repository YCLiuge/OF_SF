"""Translate a placed furniture instance into its retail HomeItem.RegisterChairs handles."""
from typing import NamedTuple

from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


class PlacedChair(NamedTuple):
    owner: int
    instance: int
    handle: int
    first_seat: int
    count: int


def controllers(instance, template):
    count = res["GardenCharacterSeats"]["seats"].get(str(template), 0)
    if count:
        yield -instance, 0, count
        # 金色星星星 has three ChairControllers with two Seats each in the CN prefab.
        if template == 5043910:
            for index in (1, 2):
                yield instance * 100 + index, index * count, count


def resolve(scene, channel, handle):
    if handle == 0 or handle == -(1 << 63):
        return None
    # Original clients send the negative instance for the first controller. Older
    # integrations also used the bare positive instance. Prefer real handles on collision.
    instance, index = divmod(handle, 100)
    candidates = (instance, handle) if handle > 0 and index in (1, 2) and instance else (abs(handle),)
    for instance in candidates:
        row = db.conn.execute(
            "SELECT player_id,furniture_detail_blob FROM furnitures "
            "WHERE scene_id=? AND channel_id=? AND furniture_id=?", (scene, channel, instance),
        ).fetchone()
        if row:
            template = pb.FurnitureDetailsInfo.FromString(row[1]).furniture_item_id
            for native, offset, count in controllers(instance, template):
                if handle == native or (handle == instance and offset == 0):
                    return PlacedChair(row[0], instance, native, offset, count)
    return None


def vacate(peers, instance, template):
    from network.msg_id import MsgId
    handles = {handle for handle, _, _ in controllers(instance, template)}
    updates = []
    for rider in peers:
        seat = rider.home_seat
        if not seat or seat[0] not in handles:
            continue
        notice = pb.SceneSitChairRsp(status=pb.StatusCode_OK, player_id=rider.player_id,
                                     chair_id=seat[0], seat_id=seat[1], is_sit=False)
        for other in peers:
            if other.running:
                other.send(MsgId.SceneSitChairRsp, notice, 0)
        updates.append((setattr, (rider, "home_seat", None)))
    return updates
