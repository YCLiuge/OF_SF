"""Private ownership history and the two native moon collection operations."""
from google.protobuf.message import DecodeError
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
from utils import db


def positive_item(blob):
    try:
        item=pb.ItemDetail.FromString(blob).main_item
    except DecodeError:
        return 0
    return owned_template(item)


def owned_template(item):
    group=item.WhichOneof("item")
    if not group or (group=="base_item" and item.base_item.num<=0):
        return 0
    return item.item_id


def remember_item(player, blob, *, connection=None):
    item=positive_item(blob)
    if item:
        conn = db.conn if connection is None else connection
        conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'got_ids',?)",
                        (player,str(item)))


def _current_item_ids(player):
    if not db.conn.execute("SELECT 1 FROM private_inventory_index WHERE player_id=?"
                           " AND template_id IS NOT NULL LIMIT 1", (player,)).fetchone():
        # Newly imported saves have no projections yet. One scan costs less than joining them all.
        return {positive_item(blob) for blob in db.get_item_detail(player)}
    # Clean instance rows already have their kind and template decoded. Stack
    # quantities and dirty instance rows still come from the original protobuf.
    actual = {key for key, in db.conn.execute("""
        SELECT DISTINCT template_id FROM private_inventory_index
        WHERE player_id=? AND template_id IS NOT NULL AND kind NOT IN ('', 'base_item')
        """, (player,))}
    rows = db.conn.execute("""
        SELECT item_detail_blob FROM items WHERE player_id=?
        UNION ALL
        SELECT i.item_detail_blob FROM items_s i
        LEFT JOIN private_inventory_index p USING (player_id, instance_id)
        WHERE i.player_id=? AND (p.kind IS NULL OR p.kind='base_item')
        """, (player, player))
    actual.update(positive_item(blob) for blob, in rows)
    return actual


def owned_ids(session,req,rsp, *, warehouse=None, hidden_items=()):
    player=session.player_id
    known={int(k) for k, in db.conn.execute("SELECT key FROM claimed_rewards WHERE player_id=? AND system='got_ids'",
                                            (player,)) if str(k).isdecimal() and 0<int(k)<=0xffffffff}
    # Migrate positive current inventory and the roster even if they predate the history ledger.
    actual=(_current_item_ids(player) if warehouse is None else
            {owned_template(detail.main_item) for pack in warehouse for detail in pack.items})
    actual.update(pb.Character.FromString(b).character_id for b in db.get_characters(player))
    actual.discard(0)
    db.conn.executemany("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'got_ids',?)",
                        [(player,str(i)) for i in actual-known])
    rsp.item_ids.extend(sorted((actual | known).difference(hidden_items)))
    return pb.StatusCode_OK


def moon_scene(mid, kind):
    config=res.index("CollectionItem","collection_item").get(mid)
    if not config or config.get("new_collection_type")!=kind:
        return None
    # The two map digits are shared with each scene's other CollectionItem markers.
    # Concert, Christmas, hotpot and school use 50..53 for scenes 1000..1003.
    area = mid // 1000 % 100
    if 1 <= area <= 5:
        return area
    if 50 <= area <= 53:
        return 1000 + area - 50
    return None


def mark(session,category,mid):
    return db.conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",
                           (session.player_id,category,str(mid))).rowcount


def collect_moon(session,req,rsp):
    mid=req.moon_id
    rsp.moon_id=mid
    if session.dungeon[0] or moon_scene(mid,10)!=session.scene_id:
        # CollectMoon's client treats BAD_REQ as "already collected" and removes
        # the local moon even if the player has never received its reward.
        return pb.StatusCode_COLLECT_MOON_NOT_MATCH
    if mid in moon_ids(session.player_id,"collected_moons") or not mark(session,"collected_moons",mid):
        return pb.StatusCode_OK
    # Of-ps' national PC collection result is five of template 124.
    from private_shop import award
    delivery=pb.ShopBuyRsp()
    pack=pb.PackNotice(status=pb.StatusCode_OK)
    award(session.player_id,{124:5},delivery,pack)
    rsp.rewards.extend(delivery.items)
    session.send(MsgId.PackNotice,pack,0)
    return pb.StatusCode_OK


def interact_moon(session,req,rsp):
    mid=req.emotion_moon_id
    if session.dungeon[0] or moon_scene(mid,11)!=session.scene_id:
        return pb.StatusCode_BAD_REQ
    mark(session,"emotion_moons",mid)
    rsp.info.moon_id=mid
    rsp.info.interacted=True
    return pb.StatusCode_OK


def moon_ids(player,category):
    values={int(k) for k, in db.conn.execute("SELECT key FROM claimed_rewards WHERE player_id=? AND system=?",
                                             (player,category)) if str(k).isdecimal()}
    old=db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns=? AND k='ids'",(player,category)).fetchone()
    if old:
        raw=old[0].decode("ascii",errors="ignore") if isinstance(old[0],bytes) else str(old[0])
        values.update(int(i) for i in raw.split(",") if i.isascii() and i.isdecimal() and len(i)<=10)
    return values


def moon_info(session,req,rsp):
    rsp.scene_id=req.scene_id
    for mid in sorted(moon_ids(session.player_id,"collected_moons")):
        if moon_scene(mid,10)==req.scene_id:
            rsp.collected_moon_ids.append(mid)
    for mid in sorted(moon_ids(session.player_id,"emotion_moons")):
        if moon_scene(mid,11)==req.scene_id:
            rsp.emotion_moons.add(moon_id=mid,interacted=True)
    return pb.StatusCode_OK
