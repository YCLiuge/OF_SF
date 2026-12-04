"""Authoritative warehouse snapshots for native login and the first client collection query."""
from local_game_wire import MAX_BODY
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db


def inventory_notices(player_id, *, occupied=None, hidden_items=()):
    """Build the login packets in stored order, with one packet per first-seen bag tag."""
    from private_appearance import available_accessory
    from proto.net_pb2 import EBagItemTag_Badge, EBagItemTag_PhoneCase
    rows = db.db.execute(
        "SELECT item_detail_blob FROM items WHERE player_id=? "
        "UNION ALL SELECT item_detail_blob FROM items_s WHERE player_id=?",
        (player_id, player_id),
    )
    notices = {}
    treasures = []
    last_tag = None
    packet = pb.PackNotice(status=pb.StatusCode_OK)
    for blob, in rows:
        # Most consecutive stored items have the same tag. Decode directly into their packet.
        detail = packet.items.add()
        detail.ParseFromString(blob)
        tag = detail.main_item.item_tag
        if hidden_items and detail.main_item.item_id in hidden_items:
            del packet.items[-1]
            continue
        if tag in (EBagItemTag_Badge, EBagItemTag_PhoneCase) and not available_accessory(detail.main_item.item_id,tag):
            del packet.items[-1]
            continue
        if tag != last_tag:
            if last_tag is not None:
                target = notices.get(tag)
                if target is None:
                    target = pb.PackNotice(status=pb.StatusCode_OK)
                target.items.append(detail)
                del packet.items[-1]
                packet = target
                detail = packet.items[-1]
            notices[tag] = packet
            last_tag = tag
        if detail.main_item.HasField("treasure"):
            treasures.append(detail)

    # Legacy repairs write items_s. Exhaust the read cursor before changing that table.
    if treasures:
        from private_treasure_dig import repair
        for detail in treasures:
            repair(player_id, detail)
    if occupied:
        from utils.pb_create import make_item
        packet = notices.setdefault(pb.EBagItemTag_Furniture, pb.PackNotice(status=pb.StatusCode_OK))
        missing = dict(occupied)
        for detail in packet.items:
            info = detail.main_item
            info.base_item.num += missing.pop(info.item_id, 0)
        for template, count in missing.items():
            packet.items.add().CopyFrom(make_item(template, count, player_id))
    return notices.values()


def _snapshot_part(items, start, end):
    part = pb.PackNotice(status=pb.StatusCode_OK)
    part.items.extend(items[start:end])
    if part.ByteSize() <= MAX_BODY:
        yield part
        return
    if end - start == 1:
        raise ValueError("warehouse item exceeds the native packet limit")
    middle = (start + end) // 2
    yield from _snapshot_part(items, start, middle)
    yield from _snapshot_part(items, middle, end)


def send_snapshot(session, packets, *, initial=False):
    """Keep item order and absolute values while bounding native packet sizes."""
    batch = 1024 if initial else 128
    counts = [len(packet.items) for packet in packets]
    # Keep ordinary saves on the established batch sizes. Leave enough of
    # the 128-frame outbox for unlock notices and queued heartbeat replies.
    if sum((count + batch - 1) // batch for count in counts) > 116:
        groups = max(1, 80 - len(counts))
        batch = max(batch, (sum(counts) + groups - 1) // groups)
    for packet, count in zip(packets, counts):
        if not count:
            continue
        if count <= batch and packet.ByteSize() <= MAX_BODY:
            session.send(MsgId.PackNotice, packet, 0, inventory_snapshot=True)
            continue
        for start in range(0, count, batch):
            for part in _snapshot_part(packet.items, start, min(start + batch, count)):
                session.send(MsgId.PackNotice, part, 0, inventory_snapshot=True)


def send_ready_snapshot(session, packets):
    # A new scene's first collection query comes from the initialized native item model.
    from private_request import set_after_commit

    send_snapshot(session, packets)
    set_after_commit(session, "warehouse_sync_phase", None)
