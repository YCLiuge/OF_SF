"""The PC weapon wire stores rolls from 0 to 100, which the client applies to the configured level curve."""
import random

from google.protobuf.message import DecodeError
from proto import net_pb2 as pb
from utils.res_loader import res


FIELDS = ("attack", "damage_balance", "critical_ratio")
_STORES = (
    ("items_s", ("player_id", "instance_id"), "item_detail_blob", pb.ItemDetail, None),
    ("private_temp_pack", ("player_id", "slot"), "detail", pb.ItemDetail, None),
    ("realm_ground_items", ("player", "scene", "channel", "idx"), "items", pb.DropItem, "items"),
    ("private_boxes", ("player_id", "zone", "dynamic", "idx"), "data", pb.TreasureBoxData, "rewards"),
)


def _groups(rule):
    prop = res.index("Weapon", "weapon_property").get(rule.get("weapon_property_i_d"), {})
    return prop.get("weapon_property_group_info", ())


def affixes(equipment, category, group, rng):
    kind = category.lower()
    pools = res.index(category, f"{kind}_random_property")
    values = res.index(category, f"{kind}_random_value")
    value_groups = "weapon_random_group_info" if category == "Weapon" else "armor_random_value_group_info"
    for slot in range(1, 5):
        options = pools.get(group.get(f"random_property{slot}_i_d"), {}).get(f"{kind}_random_property_group_info", ())
        available = [option.get("new_property_type", 0) for option in options
                     if any(row["min_level"] <= equipment.level <= row["max_level"]
                            for row in values.get(option["random_value_i_d"], {}).get(value_groups, ()))]
        if available:
            equipment.random_property.add(property_type=rng.choice(available), value=rng.randint(0, 100))


def property_roll(groups, level):
    if not groups:
        return 1, {}, max(1, level or 1)
    if level is None:
        index = random.randrange(len(groups))
        group = groups[index]
        return index + 1, group, random.randint(group["min_level"], group["max_level"])
    # Some authored weapons are fixed to level one even in high-level reward pools.
    level = max(min(g["min_level"] for g in groups), min(level, max(g["max_level"] for g in groups)))
    index, group = next((i, g) for i, g in enumerate(groups, 1) if g["min_level"] <= level <= g["max_level"])
    return index, group, level


def roll(weapon, rule, level):
    if level is None and rule.get("new_weapon_system_type") not in (1, 2, 3, 4):
        level = 1  # Equipable tools and vehicles are normally issued at level one.
    weapon.property_index, group, weapon.level = property_roll(_groups(rule), level)
    weapon.star = 1
    weapon.durability = rule.get("durability", 0)
    for field in FIELDS:
        setattr(weapon, field, random.randint(0, 100))
    del weapon.random_property[:]
    affixes(weapon, "Weapon", group, random)
    return group


def _legacy_bounds(group, scales):
    return [(int(group.get("min_" + field, 0) * scale), int(group.get("max_" + field, 0) * scale))
            for field, scale in zip(FIELDS, scales)]


def _repair(detail, player):
    if not detail.main_item.HasField("weapon"):
        return False
    weapon = detail.main_item.weapon
    rule = res.index("Weapon", "weapon").get(weapon.weapon_id)
    if rule is None or rule.get("item_i_d") != detail.main_item.item_id:
        return False
    groups = _groups(rule)
    original = groups[weapon.property_index - 1] if 1 <= weapon.property_index <= len(groups) else None
    group = original
    corrected_index = False
    if group is None or not group["min_level"] <= weapon.level <= group["max_level"]:
        for index, candidate in enumerate(groups, 1):
            if candidate["min_level"] <= weapon.level <= candidate["max_level"]:
                group = candidate
                weapon.property_index = index
                corrected_index = True
                break
    if group is None:
        return False
    rolls = tuple(getattr(weapon, field) for field in FIELDS)
    # Former inventory grants stored drawn base values. Older reward code used
    # the same values with unscaled balance and critical fields.
    normal = _legacy_bounds(original or group, (1, 100, 100))
    chest = _legacy_bounds(original or group, (1, 1, 1))
    tool_defaults = not group.get("min_attack") and rolls == (1, 1, 1)
    bounds = next((ranges for ranges in (normal, chest)
                   if all(low <= value <= high for value, (low, high) in zip(rolls, ranges))), None)
    if tool_defaults or (bounds is not None and not weapon.random_property) or any(n > 100 for n in rolls):
        for field, value, (low, high) in zip(FIELDS, rolls, bounds or normal):
            rank = 50 if tool_defaults or high == low else round(100 * (value - low) / (high - low))
            setattr(weapon, field, min(100, max(0, rank)))
        if not weapon.random_property:
            # Keep the repair stable across retried transactions and repeated pending copies.
            affixes(weapon, "Weapon", group, random.Random(f"{player}:{weapon.instance_id}:{weapon.weapon_id}"))
        return True
    return corrected_index


def migrate(conn):
    """Repair each legacy equipment encoding before inventory readers open."""
    from private_armor_stats import repair as repair_armor

    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS realm_weapon_migrations(version INTEGER PRIMARY KEY)")
        repairs = [repair for version, repair in ((1, _repair), (2, repair_armor))
                   if conn.execute("INSERT OR IGNORE INTO realm_weapon_migrations VALUES(?)", (version,)).rowcount]
        if not repairs:
            return
        for table, keys, column, message, entries in _STORES:
            if conn.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone() is None:
                continue
            order = ",".join(keys)
            arguments = ",".join("?" for _ in keys)
            cursor = (0,) * len(keys)
            while rows := conn.execute(f"SELECT {order},{column} FROM {table} WHERE ({order}) > ({arguments}) "
                                       f"AND typeof({column}) = 'blob' ORDER BY {order} LIMIT 256", cursor).fetchall():
                cursor = rows[-1][:-1]
                pending = []
                for *identity, blob in rows:
                    try:
                        record = message.FromString(blob)
                    except DecodeError:
                        continue
                    changed = False
                    for detail in getattr(record, entries) if entries else (record,):
                        for repair in repairs:
                            changed |= repair(detail, identity[0])
                    if changed:
                        pending.append((record.SerializeToString(), *identity))
                conn.executemany(f"UPDATE {table} SET {column}=? WHERE ({order})=({arguments})", pending)
