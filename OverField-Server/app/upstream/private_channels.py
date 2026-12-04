"""Numbered public plazas and player-owned homes on original PC game channels."""
from collections import Counter
from network.msg_id import MsgId
from private_furniture_catalog import MISSING_FURNITURE_MODELS
from proto import net_pb2 as pb
from server.scene_data import get_session
from utils import db
from utils.pb_create import make_item
from realm_uids import local_uid, public_uid
from utils.res_loader import res

HOME = 9999


def is_public(rules,channel):
    return rules.public_min <= channel <= rules.public_max


def owner_for(channel):
    from realm_uids import FIRST
    if channel < FIRST:
        return None
    try:
        pid=local_uid(channel)
    except (KeyError, ValueError):
        return None
    return pid if pid and db.conn.execute("SELECT 1 FROM players WHERE player_id=?",(pid,)).fetchone() else None


def tally(pid, *, channel=None):
    if channel is None:
        channel = public_uid(pid)
    db.conn.execute("UPDATE garden_info SET furniture_num=(SELECT count(*) FROM furnitures WHERE scene_id=? AND channel_id=? AND player_id=?) WHERE player_id=?",(HOME,channel,pid,pid))


def setup(rules):
    with db.conn:
        from private_garden_residents import setup as setup_residents
        setup_residents()
        from private_home_capacity import setup as setup_capacity
        setup_capacity()
        columns={r[1] for r in db.conn.execute("PRAGMA table_info(private_locations)")}
        if "channel" not in columns:db.conn.execute("ALTER TABLE private_locations ADD COLUMN channel INTEGER NOT NULL DEFAULT 1")
        db.conn.execute("CREATE TABLE IF NOT EXISTS realm_garden_migration (version INTEGER PRIMARY KEY)")
        db.conn.execute("CREATE TABLE IF NOT EXISTS realm_hand_furniture (player INTEGER PRIMARY KEY, fid INTEGER NOT NULL, item INTEGER NOT NULL)")
        db.conn.execute("CREATE INDEX IF NOT EXISTS realm_hand_furniture_by_id ON realm_hand_furniture(fid)")
        db.conn.execute("CREATE TABLE IF NOT EXISTS realm_garden_schemes "
                        "(player INTEGER NOT NULL, slot INTEGER NOT NULL CHECK(slot BETWEEN 0 AND 2), "
                        "name TEXT NOT NULL DEFAULT '', layout BLOB, PRIMARY KEY(player,slot))")
        db.conn.execute("CREATE TABLE IF NOT EXISTS realm_home_likes "
                        "(owner INTEGER, visitor INTEGER, count INTEGER NOT NULL, PRIMARY KEY(owner,visitor))")
        db.conn.execute("CREATE TABLE IF NOT EXISTS realm_like_daily "
                        "(player INTEGER PRIMARY KEY, day TEXT NOT NULL, count INTEGER NOT NULL)")
        if not db.conn.execute("SELECT 1 FROM realm_garden_migration WHERE version=1").fetchone():
            # The previous implementation had only public channel 1. Preserve every existing object and owner.
            rows=db.conn.execute("SELECT player_id,furniture_id,furniture_detail_blob FROM furnitures WHERE scene_id=? AND channel_id=1",(HOME,)).fetchall()
            for pid,fid,raw in rows:
                dest=public_uid(pid)
                new_id=fid
                while db.conn.execute("SELECT 1 FROM furnitures WHERE scene_id=? AND channel_id=? AND furniture_id=?",(HOME,dest,new_id)).fetchone():
                    new_id=db.get_instance_id(pid)
                if new_id!=fid:
                    obj=pb.FurnitureDetailsInfo.FromString(raw);obj.furniture_id=new_id;raw=obj.SerializeToString()
                db.set_furniture(HOME,dest,pid,new_id,raw)
                db.del_furniture(HOME,1,pid,fid)
                tally(pid)
            db.conn.execute("INSERT INTO realm_garden_migration VALUES(1)")
        # Unclean shutdown: nobody is online yet. A second startup sees no placements to refund.
        for pid,channel in db.conn.execute("SELECT DISTINCT player_id,channel_id FROM furnitures WHERE scene_id=? AND channel_id>0 AND channel_id < ?",(HOME,rules.uid_start)).fetchall():
            reclaim(pid,channel)
        from private_garden_ids import reserve_chair_ids
        reserve_chair_ids()
        for (pid,) in db.conn.execute("SELECT player_id FROM garden_info").fetchall():tally(pid)


def selected(s,r):
    target=r.channel_label
    # The player menu sends just the target's public label when the two
    # characters are not already loaded in the same room.
    if not r.scene_id and not target and r.target_player_label:
        from private_scene_travel import follow_channel
        return follow_channel(s, r)
    if r.scene_id not in s.valid_scenes:
        return None, pb.StatusCode_BAD_REQ
    if r.target_player_label:
        if r.scene_id != HOME or (target and target != r.target_player_label):
            from private_scene_travel import follow_channel
            return follow_channel(s, r)
        target=r.target_player_label
        if is_public(s.realm_rules,target):return None,pb.StatusCode_SCENE_CHANNEL_NOT_EXIST
    if not target:
        target=s.channel_id if is_public(s.realm_rules,s.channel_id) or r.scene_id==s.scene_id else s.realm_rules.public_min
    return (r.scene_id, target), room_status(s, r.scene_id, target)


def room_status(s, scene, target):
    if is_public(s.realm_rules,target):
        return pb.StatusCode_OK
    owner=owner_for(target)
    if scene!=HOME or not owner:return pb.StatusCode_SCENE_CHANNEL_NOT_EXIST
    if owner != s.player_id:
        from private_friends import state
        if pb.FriendStatus_BLACK in (state(s.player_id, owner), state(owner, s.player_id)):
            return pb.StatusCode_FRIEND_BLACK
        if not db.get_garden_info(owner)[4]:
            return pb.StatusCode_SCENE_CHANNEL_PRIVATE
    return pb.StatusCode_OK


def restore(s,saved,valid_scenes):
    if not saved or saved[0] not in valid_scenes:
        s.channel_id=s.realm_rules.public_min
        return
    scene,ch=saved
    if room_status(s, scene, ch) == pb.StatusCode_OK:
        s.scene_id,s.channel_id=scene,ch
    else:
        s.scene_id,s.channel_id=HOME,s.realm_rules.public_min


def room_limit(s):
    rules=s.realm_rules
    if is_public(rules,s.channel_id):return rules.public_furniture_limit
    if s.channel_id==public_uid(s.player_id):return rules.home_furniture_limit or None
    return rules.visitor_furniture_limit


def count_here(s):
    if is_public(s.realm_rules,s.channel_id) and s.realm_rules.public_furniture_scope=="realm":
        return db.conn.execute("SELECT count(*) FROM furnitures WHERE scene_id=? AND channel_id BETWEEN ? AND ? AND player_id=?",(HOME,s.realm_rules.public_min,s.realm_rules.public_max,s.player_id)).fetchone()[0]
    return db.conn.execute("SELECT count(*) FROM furnitures WHERE scene_id=? AND channel_id=? AND player_id=?",(HOME,s.channel_id,s.player_id)).fetchone()[0]


def bag_adjust(pid,item_id,amount):
    raw=db.get_item_detail(pid,item_id=item_id)
    item=pb.ItemDetail.FromString(raw) if raw else make_item(item_id,0,pid)
    if not item or item.main_item.item_tag!=pb.EBagItemTag_Furniture or item.main_item.WhichOneof("item")!="base_item":
        raise ValueError("Unknown furniture inventory item")
    if item.main_item.base_item.num+amount<0:return None
    item.main_item.base_item.num+=amount
    db.set_item_detail(pid,item.SerializeToString(),item_id=item_id)
    return item


def occupied(player):
    """The retail bag keeps owned quantity and occupancy in separate maps."""
    return dict(db.conn.execute("""
        SELECT template,SUM(n) FROM (
            SELECT template,count(*) AS n FROM temp.home_weights WHERE owner=? GROUP BY template
            UNION ALL SELECT item,1 FROM realm_hand_furniture WHERE player=?
        ) GROUP BY template""", (player, player)))


def owned_pack(player, notice):
    furniture = [i for i, detail in enumerate(notice.items)
                 if detail.pack_type == pb.ItemDetail.PackType_Inventory and
                 detail.main_item.item_tag == pb.EBagItemTag_Furniture and detail.main_item.HasField("base_item")]
    if furniture:
        reserved = occupied(player)
        if reserved:
            copy = pb.PackNotice()
            copy.CopyFrom(notice)
            for i in furniture:
                info = copy.items[i].main_item
                info.base_item.num += reserved.get(info.item_id, 0)
            return copy
    return notice


def release_occupied(session, template, count):
    # OnFurnitureItemChangeNotice subtracts this delta. Public scene removals alone only remove the model.
    notice = pb.FurnitureItemChangeNotice(status=pb.StatusCode_OK)
    notice.furniture_item_info.item_id = template
    notice.furniture_item_info.num = count
    session.send(MsgId.FurnitureItemChangeNotice, notice, 0)


def held_furniture(player):
    return db.conn.execute("SELECT fid,item FROM realm_hand_furniture WHERE player=?", (player,)).fetchone()


def vacate_held(session, fid, item):
    from private_furniture_chairs import vacate
    from server.scene_data import room_members
    peers = [peer for peer in room_members(session) if not getattr(peer, "mp_room_team", 0)]
    return vacate(peers, fid, item)


def return_hand(player, session=None, *, expected=None):
    """Return the active placement preview to the bag exactly once."""
    row = held_furniture(player)
    if row is None or (expected is not None and row[0] != expected):
        return
    fid, item_id = row
    item = bag_adjust(player, item_id, 1)
    if item is None:
        raise ValueError("Invalid reserved furniture template")
    db.conn.execute("DELETE FROM realm_hand_furniture WHERE player=?", (player,))
    if session is not None:
        session.commit_callbacks.extend(vacate_held(session, fid, item_id))
        if expected is None:
            from private_request import set_after_commit
            set_after_commit(session, "returned_hand_id", fid)
        session.send(MsgId.PackNotice, pb.PackNotice(status=pb.StatusCode_OK, items=[item]), 0)
    return fid


def recover_missing_furniture(player):
    """Refund placements when their owner enters, after the import receipt is sealed."""
    placeholders = ",".join("?" for _ in MISSING_FURNITURE_MODELS)
    rows = db.conn.execute(
        f"SELECT channel,fid,template FROM temp.home_weights WHERE owner=? AND template IN ({placeholders})",
        (player, *MISSING_FURNITURE_MODELS),
    ).fetchall()
    if not rows:
        return
    home = public_uid(player)
    refunds = Counter()
    for channel, fid, template in rows:
        if channel == home:
            db.conn.execute("DELETE FROM garden_residents WHERE owner=? AND furniture=?", (player, fid))
        db.del_furniture(HOME, channel, player, fid)
        refunds[template] += 1
    for template, quantity in refunds.items():
        bag_adjust(player, template, quantity)
    tally(player, channel=home)


def reclaim(pid,channel,player=None,*,notify_peers=False):
    rows=db.conn.execute("SELECT furniture_id,furniture_detail_blob FROM furnitures WHERE scene_id=? AND channel_id=? AND player_id=?",(HOME,channel,pid)).fetchall()
    if not rows:return []
    from private_furniture_chairs import vacate
    peers = [peer for peer in get_session() if peer.scene_id == HOME and peer.channel_id == channel
             and not peer.dungeon[0] and not getattr(peer, "mp_room_team", 0)] if player or notify_peers else []
    updates = []
    bag=pb.PackNotice(status=pb.StatusCode_OK)
    amounts=Counter()
    for fid,raw in rows:
        item_id=pb.FurnitureDetailsInfo.FromString(raw).furniture_item_id
        amounts[item_id]+=1
        if item_id==5044010:
            from private_gomoku import remove_table
            remove_table(channel,fid)
        db.del_furniture(HOME,channel,pid,fid)
        if player or notify_peers:
            msg=pb.SceneGardenFurnitureRemoveNotice(status=pb.StatusCode_OK,furniture_id=fid,item_id=item_id)
            updates.extend(vacate(peers, fid, item_id))
            for peer in peers:
                peer.send(MsgId.SceneGardenFurnitureRemoveNotice,msg,0)
    for item_id,n in amounts.items():bag.items.add().CopyFrom(bag_adjust(pid,item_id,n))
    if player:
        player.commit_callbacks.extend(updates)
        if player.running:
            player.send(MsgId.PackNotice,bag,0)
            for template, count in amounts.items():
                release_occupied(player, template, count)
    return updates


def change(s,new_scene,new_channel):
    if (s.scene_id, s.channel_id) != (new_scene, new_channel):
        s.scene_player.ClearField("status")
        if s.scene_id == HOME:
            return_hand(s.player_id, s)
        if s.scene_id == HOME and is_public(s.realm_rules, s.channel_id):
            reclaim(s.player_id, s.channel_id, s)
        s.home_seat = None
    if new_scene==HOME and s.channel_id!=new_channel:
        owner=owner_for(new_channel)
        if owner and owner!=s.player_id:db.conn.execute("UPDATE garden_info SET access_num=access_num+1 WHERE player_id=?",(owner,))
    if new_scene == HOME and s.scene_id == HOME and s.channel_id != new_channel:
        from private_newcomer import record
        record(s, 156)
    s.scene_id,s.channel_id=new_scene,new_channel


def fill_garden(s,world):
    if s.scene_id!=HOME:return
    owner=owner_for(s.channel_id)
    for _,_,pid,fid,raw in db.get_furniture(HOME,s.channel_id):
        obj=world.garden_furniture_info_map[fid]
        obj.ParseFromString(raw)
        if obj.furniture_item_id in MISSING_FURNITURE_MODELS:
            del world.garden_furniture_info_map[fid]
            continue
        world.furniture_player_map[fid]=pid
        if pid!=owner:
            other=world.other_player_furniture_info_map[fid];other.player_id=pid;other.furniture_info.CopyFrom(obj)
    if owner:
        world.likes_num,world.access_player_num,*_=db.get_garden_info(owner)
        if owner != s.player_id and db.get_garden_info(owner)[4]:
            from private_garden_likes import day_key, remaining
            world.left_like_num = remaining(s, day_key())
        row=db.conn.execute("SELECT player_name FROM players WHERE player_id=?",(owner,)).fetchone()
        if row:world.garden_name=row[0]
    players = [peer.player_id for peer in get_session() if peer.scene_id == HOME and peer.channel_id == s.channel_id]
    if not s.logged_in:
        players.append(s.player_id)
    if players:
        placeholders = ",".join("?" for _ in players)
        held = {pid:(fid,item) for pid,fid,item in db.conn.execute(
            f"SELECT player,fid,item FROM realm_hand_furniture WHERE player IN ({placeholders})",players)}
        for player in players:
            if player in held:
                fid,item=held[player]
                if item in MISSING_FURNITURE_MODELS:
                    continue
                shown=world.player_handing_furniture_info_map[fid]
                shown.player_id=player
                shown.furniture_info.furniture_id=fid
                shown.furniture_info.furniture_item_id=item
    catalog = res.index("HomeItem", "home_item", "item_i_d")
    points = sum(catalog.get(entry.furniture_item_id, {}).get("home_item_point_num", 0)
                 for entry in world.garden_furniture_info_map.values())
    world.furniture_current_point_num = min(points, 0xffffffff)
