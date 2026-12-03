"""Personal ground loot from monsters placed in native field battles and encounters."""
import random

from private_inventory import receive
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_item
from utils.res_loader import res


def setup(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS realm_ground_items(
            player INTEGER NOT NULL REFERENCES players(player_id) ON DELETE CASCADE,
            scene INTEGER NOT NULL, channel INTEGER NOT NULL, idx INTEGER NOT NULL,
            items BLOB NOT NULL, PRIMARY KEY(player,scene,channel,idx)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS realm_encounter_kills(
            player INTEGER NOT NULL REFERENCES players(player_id) ON DELETE CASCADE,
            scene INTEGER NOT NULL, encounter INTEGER NOT NULL, unit INTEGER NOT NULL,
            idx INTEGER NOT NULL, next_roll INTEGER NOT NULL,
            PRIMARY KEY(player,scene,encounter,unit,idx)) WITHOUT ROWID;
    """)


def source(session, req):
    from private_field_activities import ENCOUNTER, now
    if session.dungeon[0]:
        return None
    bindings = res["EncounterMonsterNodes"]["encounters"]
    encounters = res.index("BattleEncounter","battle_encounter")
    stamp = int(now().timestamp())
    signature = [req.monster_id, req.monster_index]
    flag = getattr(session, "active_flag", None)
    if flag and flag[0] == session.scene_id:
        battle = flag[1]
        if signature in res["NormalMonsterNodes"]["normal_battles"].get(str(battle), ()):
            # A failed/restarted normal battle reuses the same kill ledger. Its next
            # completed victory opens a new round, independently of encounter timers.
            row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns=? AND k=?",
                                  (session.player_id, f"flag_wins:{session.scene_id}", str(battle))).fetchone()
            return battle, int(row[0]) + 1 if row else 1, 1, None
    candidates = [(key,started,encounters[key]["c_d"],cycle) for key,started,cycle in db.conn.execute(
        "SELECT id,started,available FROM realm_field_activities WHERE player=? AND scene=? AND kind=? "
        "AND state=? AND started<>0", (session.player_id,session.scene_id,ENCOUNTER,pb.Start))
        if signature in bindings.get(str(key), ()) and 0 <= stamp-started <= encounters[key]["live_timer"]]
    return candidates[0] if len(candidates)==1 else None


_pool_cache = None
_PURPLE_QUALITY = 4
_FIELD_RARE_BOOST = (0, 19, 36, 52, 67, 80)


def loot_limits(player, *, world_bonuses=False):
    from private_world_levels import tiers
    captain, selected = db.get_players_info(player, "level,world_level")
    levels = tiers()
    tier = min(max(selected, min(levels)), max(levels))
    world_cap = levels[tier]["monster_level"]
    maximum = world_cap if world_bonuses else min(max(1, captain), world_cap)
    return captain, tier + 1, maximum


def _catalogue():
    global _pool_cache
    items = res.index("Item","item")
    if _pool_cache is None or _pool_cache[0] is not items:
        equipment = res["ReleasedEquipment"]["equipment_ids"]
        mats = {row["get_item_i_d"] for row in res["Spin"]["spin_item"]["datas"]
                if row.get("new_spin_type")==1 and row.get("spin_level")==1 and row.get("get_item_i_d")}
        pools = {2:[], 3:[], 8:[]}
        for item_id in sorted(set(equipment) | mats):
            row = items.get(item_id,{})
            tag = row.get("new_bag_item_tag")
            if tag in pools:
                pools[tag].append((item_id,row.get("quality",0)))
        field_equipment = {
            tag: ([item for item, quality in pools[tag] if quality < _PURPLE_QUALITY],
                  [item for item, quality in pools[tag] if quality >= _PURPLE_QUALITY])
            for tag in (2, 3)
        }
        _pool_cache = (items, pools, {}, field_equipment)
    return _pool_cache


def drop_pools(grade):
    _, pools, levels, _ = _catalogue()
    if grade not in levels:
        levels[grade] = {tag:[key for key,quality in values if tag==8 or quality <= grade]
                         for tag,values in pools.items()}
    return levels[grade]


def field_equipment(tag, tier, rng):
    _, _, _, eligible = _catalogue()
    ordinary, rare = eligible[tag]
    if not ordinary or not rare:
        return rng.choice(ordinary or rare)
    # Use the published equipment catalogue's rarity ratio as this realm's
    # base. The retail text gives the relative bonus, but no base probability.
    population = len(ordinary) + len(rare)
    rare_weight = len(rare) * (100 + _FIELD_RARE_BOOST[tier])
    return rng.choice(rare if rng.randrange(population * 100) < rare_weight else ordinary)


def equipment_level(item, tag, maximum):
    kind = "weapon" if tag==2 else "armor"
    table = kind.title()
    definition = res.index(table,kind,"item_i_d")[item]
    key = definition.get(kind+"_property_i_d")
    record = res.index(table,kind+"_property").get(key,{})
    groups = record.get(kind+"_property_group_info",())
    # Some published weapons have a single level-one attribute group even for
    # a level-100 player. Only roll inside a range the template can represent.
    maximum = min(maximum,max((g["max_level"] for g in groups),default=1))
    return random.randint(1,maximum)


def roll(session, *, encounter=False):
    # of-ps cc4dc52e ordinary monster policy. Reward pools for 9007 and 9010
    # have no verified spawn in these prefabs and cannot enter this path.
    if random.randrange(100) >= session.realm_rules.ordinary_ground_drop_percent:
        return []
    player = session.player_id
    _, grade, maximum = loot_limits(player, world_bonuses=encounter)
    pools = drop_pools(grade)
    categories = [(tag,weight) for tag,weight in ((2,1),(3,4),(8,2)) if pools[tag]]
    if not categories:
        return []
    tags,weights = zip(*categories)
    items = []
    for _ in range(random.randint(1,2)):
        tag = random.choices(tags,weights)[0]
        template = (field_equipment(tag, grade - 1, random) if encounter and tag in (2, 3)
                    else random.choice(pools[tag]))
        item = make_item(template,random.randint(1,3) if tag==8 else 1,player,
                         equipment_level=None if tag==8 else equipment_level(template,tag,maximum))
        item.pack_type = pb.ItemDetail.PackType_TempStorageArea
        items.append(item)
    return items


def monster(session,req,rsp):
    origin = source(session,req)
    if origin is None:
        scene = res.index("Scene", "scene").get(session.scene_id, {})
        if scene.get("new_scene_type") in (1, 3):
            return pb.StatusCode_BAD_REQ
        return pb.StatusCode_PlayerNotInDungeon
    encounter,started,cooldown,cycle = origin
    rsp.monster_index = req.monster_index
    # The client repeats the same index for some siblings. A scene change or a
    # reconnect can also restart the encounter before its normal cooldown.
    first = db.conn.execute(
        "INSERT INTO realm_encounter_kills VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(player,scene,encounter,unit,idx) DO UPDATE SET next_roll=excluded.next_roll "
        "WHERE realm_encounter_kills.next_roll<=?",
        (session.player_id,session.scene_id,encounter,req.monster_id,req.monster_index,started+max(1,cooldown),started)
    ).rowcount
    if not first:
        return pb.StatusCode_OK
    from private_panel_quests import monster_defeated
    monster_defeated(session, req.monster_id)
    from private_part_time import record as part_time
    part_time(session, 86)
    from private_bless_tasks import record
    record(session,86)
    from private_activity_fragments import grant
    grant(session, 1101)
    if not session.realm_rules.ordinary_ground_drop_percent:
        return pb.StatusCode_OK
    from private_encounter_gifts import for_battle
    if cycle is not None and for_battle(session,encounter,cycle,started):
        return pb.StatusCode_OK
    items = roll(session, encounter=cycle is not None)
    if items:
        row = db.conn.execute("INSERT INTO player_kv(player_id,ns,k,v) VALUES(?,'ground','seq',1) "
                              "ON CONFLICT(player_id,ns,k) DO UPDATE SET v=v+1 RETURNING v",
                              (session.player_id,)).fetchone()
        gift = pb.DropItem(index=row[0],items=items)
        db.conn.execute("INSERT INTO realm_ground_items VALUES(?,?,?,?,?)",
                        (*scope(session),gift.index,gift.SerializeToString()))
        rsp.drop_item.CopyFrom(gift)
    return pb.StatusCode_OK


def scope(session):
    return session.player_id, session.scene_id, session.channel_id


def fill(session, data):
    if not session.dungeon[0]:
        for blob, in db.conn.execute("SELECT items FROM realm_ground_items WHERE player=? AND scene=? AND channel=? "
                                     "ORDER BY idx",scope(session)):
            data.drop_items.add().ParseFromString(blob)


_GIFT_WHERE = " WHERE player=? AND scene=? AND channel=? AND idx=?"


def pending(location,index):
    row = db.conn.execute("SELECT items FROM realm_ground_items"+_GIFT_WHERE,(*location,index)).fetchone()
    return pb.DropItem.FromString(row[0]) if row else None


def pickup(session, req, rsp):
    if session.dungeon[0]:
        return pb.StatusCode_BAD_REQ
    key = (*scope(session),req.drop_item_index)
    gift = pending(scope(session),req.drop_item_index)
    if gift is None:
        return pb.StatusCode_BAD_REQ
    if req.pick_index == -1:
        selected = list(gift.items)
        del gift.items[:]
    elif 1 <= req.pick_index <= len(gift.items):
        selected = [gift.items[req.pick_index-1]]
        del gift.items[req.pick_index-1]
    else:
        return pb.StatusCode_BAD_REQ
    status = receive(session,selected,rsp.items)
    if status != pb.StatusCode_OK:
        return status
    if gift.items:
        db.conn.execute("UPDATE realm_ground_items SET items=?"+_GIFT_WHERE,(gift.SerializeToString(),*key))
    else:
        db.conn.execute("DELETE FROM realm_ground_items"+_GIFT_WHERE,key)
    return pb.StatusCode_OK
