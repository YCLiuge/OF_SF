"""Personal ground loot from monsters placed in native field battles and encounters."""
from bisect import bisect_left, bisect_right
import random
from typing import NamedTuple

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
_LOOT_LEVEL_SPAN = 10


def _tier_and_cap(selected):
    from private_world_levels import tiers

    levels = tiers()
    tier = min(max(selected, min(levels)), max(levels))
    return tier, levels[tier]["monster_level"]


def _level_band(anchor, maximum):
    return max(1, anchor - _LOOT_LEVEL_SPAN), maximum


def combat_equipment_band(selected):
    """Use the field combat range for scalable dungeon and challenge rewards."""
    tier, cap = _tier_and_cap(selected)
    if tier:
        return _level_band(cap, cap)
    return None


def loot_limits(player, *, supply=False, ordinary=False, legacy=False, dungeon=False):
    from private_world_levels import map_chest_equipment_cap

    captain, selected = db.get_players_info(player, "level,world_level")
    tier, maximum = _tier_and_cap(selected)
    legacy = legacy or (dungeon and tier == 0)
    if legacy or (tier == 0 and ordinary):
        maximum = min(max(1, captain), maximum)
    elif supply and not dungeon:
        maximum = map_chest_equipment_cap(captain, tier, maximum)
    # Before the first world trial, let the floor grow with the player.
    anchor = maximum if tier else min(captain, maximum)
    band = (1, maximum) if legacy else _level_band(anchor, maximum)
    return captain, tier + 1, band


class GearPool(NamedTuple):
    all: tuple
    common: tuple
    rare: tuple


def _equipment_levels(items):
    supported = {}
    for table, tag in (("Weapon", 2), ("Armor", 3)):
        kind = table.lower()
        definitions = res.index(table, kind, "item_i_d")
        properties = res.index(table, kind + "_property")
        for item, row in items.items():
            if row.get("new_bag_item_tag") != tag:
                continue
            rule = definitions.get(item)
            if not rule:
                continue
            groups = properties.get(rule.get(kind + "_property_i_d"), {}).get(kind + "_property_group_info", ())
            supported[item] = tuple(sorted({level for group in groups
                                            for level in range(group["min_level"], group["max_level"] + 1)}))
    return supported


class LootCatalogue:
    def __init__(self, items):
        self.items = items
        released = sorted(set(res["ReleasedEquipment"]["equipment_ids"]))
        self.gear = {tag: tuple(item for item in released
                                if items.get(item, {}).get("new_bag_item_tag") == tag)
                     for tag in (2, 3)}
        self.materials = tuple(sorted({row["get_item_i_d"] for row in res["Spin"]["spin_item"]["datas"]
                                       if row.get("new_spin_type") == 1 and row.get("spin_level") == 1
                                       and items.get(row.get("get_item_i_d"), {}).get("new_bag_item_tag") == 8}))
        self.levels = _equipment_levels({item: items[item] for pool in self.gear.values() for item in pool})
        self.rare_counts = {tag: sum(self._is_rare(item) for item in pool) for tag, pool in self.gear.items()}
        self.bands = {}

    def _is_rare(self, item):
        return self.items[item].get("quality", 0) >= _PURPLE_QUALITY

    def _has_level(self, item, low, high):
        levels = self.levels.get(item, ())
        start = bisect_left(levels, low)
        return start < len(levels) and levels[start] <= high

    def gear_pools(self, grade, band):
        key = grade, band
        if key not in self.bands:
            low, high = band
            pools = {}
            for tag, entries in self.gear.items():
                eligible = tuple(item for item in entries
                                 if (grade is None or self.items[item].get("quality", 0) <= grade)
                                 and self._has_level(item, low, high))
                pools[tag] = GearPool(eligible, tuple(item for item in eligible if not self._is_rare(item)),
                                      tuple(item for item in eligible if self._is_rare(item)))
            self.bands[key] = pools
        return self.bands[key]


def _catalogue():
    global _pool_cache
    items = res.index("Item", "item")
    if _pool_cache is None or _pool_cache.items is not items:
        _pool_cache = LootCatalogue(items)
    return _pool_cache


def gear_pools(grade, band):
    return _catalogue().gear_pools(grade, band)


def field_equipment(tag, tier, band, rng):
    catalogue = _catalogue()
    _, common, rare = catalogue.gear_pools(None, band)[tag]
    if not common or not rare:
        return rng.choice(common or rare)
    # Keep the previous rarity odds after filtering templates by level.
    population = len(catalogue.gear[tag])
    rare_weight = catalogue.rare_counts[tag] * (100 + _FIELD_RARE_BOOST[tier])
    return rng.choice(rare if rng.randrange(population * 100) < rare_weight else common)


def equipment_levels(item, band):
    low, high = band
    levels = _catalogue().levels.get(item, ())
    start, stop = bisect_left(levels, low), bisect_right(levels, high)
    return levels[start:stop]


def equipment_level(item, band):
    levels = equipment_levels(item, band)
    return levels[random.randint(0, len(levels) - 1)]


def roll(session, *, encounter=False):
    # of-ps cc4dc52e ordinary monster policy. Reward pools for 9007 and 9010
    # have no verified spawn in these prefabs and cannot enter this path.
    if random.randrange(100) >= session.realm_rules.ordinary_ground_drop_percent:
        return []
    _, grade, band = loot_limits(session.player_id, ordinary=not encounter)
    catalogue = _catalogue()
    gear = catalogue.gear_pools(None if encounter else grade, band)
    pools = {2: gear[2].all, 3: gear[3].all, 8: catalogue.materials}
    categories = [(tag, weight) for tag, weight in ((2, 1), (3, 4), (8, 2)) if pools[tag]]
    if not categories:
        return []
    tags, weights = zip(*categories)
    items = []
    for _ in range(random.randint(1, 2)):
        tag = random.choices(tags, weights)[0]
        template = (field_equipment(tag, grade - 1, band, random) if encounter and tag in gear
                    else random.choice(pools[tag]))
        item = make_item(template, random.randint(1, 3) if tag == 8 else 1, session.player_id,
                         equipment_level=None if tag == 8 else equipment_level(template, band))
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
