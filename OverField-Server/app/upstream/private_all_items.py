"""Award one of each national warehouse template through its native inventory representation."""
from datetime import datetime, timezone

from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_item
from utils.res_loader import res
from private_entitlements import CHAT_EMOTES_WITHOUT_SPRITES, CURRENCY_IDS, equipable_weapons, playable_characters
from private_gameplay_transaction import Rejected


def _templates(definitions):
    """Start with the actual bag, plus inventory collections kept on separate retail screens."""
    rows = res.index("Item", "item")
    collection = (set(definitions.fashion) | set(definitions.phone_items)
                  | set(definitions.head_stickers) | set(definitions.appearance_items))
    expressions = {key for key in definitions.items if rows[key]["new_bag_item_tag"] == pb.EBagItemTag_Expression}
    collection.update(expressions - CHAT_EMOTES_WITHOUT_SPRITES.keys())
    instances = dict.fromkeys(equipable_weapons(), "weapon")
    for table, section, kind in (("Armor", "armor", "armor"), ("Poster", "poster", "poster"), ("Pet", "pet", "pet")):
        for key, row in res.index(table, section).items():
            if key not in rows or (kind != "pet" and row.get("item_i_d") != key):
                continue
            instances[key] = kind
    from private_treasure_dig import POOLS
    instances.update(dict.fromkeys(POOLS, "treasure"))
    inscriptions = {key for key, row in res.index("Inscription", "inscription").items()
                    if row.get("item_i_d") == key and row.get("inscription_group_info")}
    # CollectionItem rows mark world objects, not warehouse stock. Player abilities,
    # level counters and product SKUs likewise require their own gameplay operations.
    ordinary = {key for key, row in rows.items()
                if (row.get("new_u_i_tag") or row["new_bag_item_tag"] in
                    (pb.EBagItemTag_Material, pb.EBagItemTag_Recipe, pb.EBagItemTag_CharacterBadge,
                     pb.EBagItemTag_MusicNote, pb.EBagItemTag_Gift, pb.EBagItemTag_Item))
                and row["new_bag_item_tag"] not in (pb.EBagItemTag_Weapon, pb.EBagItemTag_Armor,
                    pb.EBagItemTag_Poster, pb.EBagItemTag_Pet, pb.EBagItemTag_TreasureMap,
                    pb.EBagItemTag_Inscription, pb.EBagItemTag_Currency)}
    ordinary.update(CURRENCY_IDS)
    ordinary.update(definitions.furniture)
    return ordinary, collection, instances, inscriptions, playable_characters()


def grant_missing_roster(player, characters, packet, balances):
    from private_gacha import award
    # Older imports can contain IDs beyond the saved allocation sequence.
    db.conn.execute("""INSERT INTO instance(player_id,instance_id)
        SELECT ?,coalesce(max(instance_id),0) FROM items_s WHERE player_id=?
        ON CONFLICT(player_id) DO UPDATE SET instance_id=max(instance_id,excluded.instance_id)""", (player, player))
    known = {row[0] for row in db.conn.execute("SELECT character_id FROM characters WHERE player_id=?", (player,))}
    missing = characters - known
    for key in sorted(missing):
        award(player, key, pb.ItemDetail(), packet, balances=balances)
    return len(missing)


def grant_all_items(session, change):
    """Stage the grant within a GameplayWrite. The caller owns the one-time receipt and transaction."""
    from private_pets import capacity, owned_pets
    from private_wishes import send_mail

    player = session.player_id
    stacks, collection, instances, inscriptions, characters = _templates(session.entitlements)
    pet_slots = max(0, capacity(player) - sum(1 for _ in owned_pets(player)))
    overflow = []
    packet = pb.PackNotice(status=pb.StatusCode_OK)
    count = grant_missing_roster(player, characters, packet, change.balances)
    # Recruiting issues starter outfits and weapons, so take this snapshot after the roster grant.
    owned = dict(db.conn.execute("SELECT item_id,item_detail_blob FROM items WHERE player_id=?", (player,)))
    for key in sorted(stacks | collection | instances.keys() | inscriptions):
        if len(packet.items) >= 256:
            change.notices.append((MsgId.PackNotice, packet))
            packet = pb.PackNotice(status=pb.StatusCode_OK)
        if key in instances:
            kind = instances[key]
            if kind == "pet":
                if not pet_slots:
                    overflow.append((key, 1))
                    continue
                pet_slots -= 1
            detail = make_item(key, 1, player)
            if not detail or detail.main_item.WhichOneof("item") != kind:
                raise Rejected(pb.StatusCode_CFG_NOT_FOUND)
            db.set_item_detail(player, detail.SerializeToString(), instance_id=getattr(detail.main_item, kind).instance_id)
        else:
            raw = owned.get(key)
            detail = pb.ItemDetail.FromString(raw) if raw else make_item(key, 1, player)
            info = detail.main_item
            kind = info.WhichOneof("item")
            if key in inscriptions or key in session.entitlements.fashion:
                expected = "inscription" if key in inscriptions else "outfit"
                if raw and kind == expected:
                    continue
                if kind != expected:
                    # Early blessing-tree grants wrote some outfits as integer stacks.
                    detail = make_item(key, 1, player)
            elif kind != "base_item":
                raise Rejected(pb.StatusCode_CFG_NOT_FOUND)
            elif raw:
                if (key in collection and info.base_item.num) or info.base_item.num == 0xffffffff:
                    continue
                info.base_item.num += 1
            db.set_item_detail(player, detail.SerializeToString(), item_id=key)
        packet.items.add().CopyFrom(detail)
        count += 1
    if packet.items:
        change.notices.append((MsgId.PackNotice, packet))
    if overflow:
        mid = send_mail(player, "全物品兑换 · 宠物", "这些宠物已为你保留，腾出仓库空间后可领取。",
                        overflow, datetime.now(timezone.utc), None, sender="区服公告")
        notice = pb.ReceiveMailNotice(status=pb.StatusCode_OK)
        notice.mail.ParseFromString(db.get_mail(player, mid))
        change.notices.append((MsgId.ReceiveMailNotice, notice))
    return count + len(overflow)
