"""Private home load is measured in national furniture points; owner object quotas are separate."""
from private_furniture_catalog import MISSING_FURNITURE_MODELS
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


def points(template):
    if template in MISSING_FURNITURE_MODELS:
        return 0
    row = res.index("HomeItem", "home_item", "item_i_d").get(template, {})
    return row.get("home_item_point_num", 0)


def maximum(owner):
    from private_life_skills import clock, import_legacy, tiers
    kind, skill = pb.LIFE_TYPE_Making, 34200
    sql = "SELECT level,due FROM realm_life_study WHERE player=? AND kind=? AND skill=?"
    row = db.conn.execute(sql, (owner, kind, skill)).fetchone()
    if row is None and db.conn.execute(
            "SELECT 1 FROM player_kv WHERE player_id=? AND ns='life_skill' AND k=?", (owner, str(kind))).fetchone():
        import_legacy(owner)
        row = db.conn.execute(sql, (owner, kind, skill)).fetchone()
    level, due = row or (0, 0)
    # A visitor can query an offline owner's house after training finishes, before their next ping.
    level += int(0 < due <= clock())
    levels = tiers(kind, skill)
    bonus = int(levels[min(level, len(levels)) - 1]["spell_param1"]) if level > 0 and levels else 0
    config = res.index("GlobalConfig", "config", "key")
    return int(config["PrivateHomeItemPointMax"]["values"][0]) + bonus


def setup():
    conn = db.conn
    # Initial grants and public placement limits look up an owner across channels.
    conn.execute("CREATE INDEX IF NOT EXISTS furniture_owner_scene_channel "
                 "ON furnitures(player_id,scene_id,channel_id,furniture_id)")
    conn.create_function("private_home_item", 1, lambda raw:
                         pb.FurnitureDetailsInfo.FromString(raw).furniture_item_id, deterministic=True)
    conn.create_function("private_home_weight", 1, points, deterministic=True)
    # This connection owns all live placements. The temp index follows writes and rollbacks,
    # including INSERT OR REPLACE, without parsing room-wide protobufs on every edit.
    conn.execute("""CREATE TEMP TABLE IF NOT EXISTS home_weights(
        scene INTEGER, channel INTEGER, owner INTEGER, fid INTEGER, template INTEGER, weight INTEGER,
        PRIMARY KEY(scene,channel,owner,fid)) WITHOUT ROWID""")
    conn.execute("DELETE FROM temp.home_weights")
    conn.execute("CREATE INDEX IF NOT EXISTS temp.home_occupied_by_owner ON home_weights(owner,template)")
    cols = ("scene_id,channel_id,player_id,furniture_id,private_home_item(furniture_detail_blob),"
            "private_home_weight(private_home_item(furniture_detail_blob))")
    conn.execute(f"INSERT INTO home_weights SELECT {cols} FROM furnitures WHERE scene_id=9999")
    del_row = """DELETE FROM home_weights WHERE scene=OLD.scene_id AND channel=OLD.channel_id
                 AND owner=OLD.player_id AND fid=OLD.furniture_id;"""
    add_row = """INSERT OR REPLACE INTO home_weights SELECT NEW.scene_id,NEW.channel_id,NEW.player_id,
                 NEW.furniture_id,private_home_item(NEW.furniture_detail_blob),
                 private_home_weight(private_home_item(NEW.furniture_detail_blob)) WHERE NEW.scene_id=9999;"""
    for event, statements in (("insert",add_row),("delete",del_row),("update",del_row+add_row)):
        conn.execute(f"CREATE TEMP TRIGGER IF NOT EXISTS home_weight_{event} AFTER {event} ON main.furnitures BEGIN {statements} END")


def used(channel):
    return db.conn.execute("SELECT COALESCE(SUM(weight),0) FROM home_weights WHERE scene=9999 AND channel=?",
                           (channel,)).fetchone()[0]


def can_place(session, template):
    if session.channel_id < session.realm_rules.uid_start:
        return True
    from private_channels import owner_for
    return used(session.channel_id) + points(template) <= maximum(owner_for(session.channel_id))
