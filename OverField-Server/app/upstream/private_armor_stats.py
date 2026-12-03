"""Armor loot and repair using the native equipment rank encoding."""

import random

from proto import net_pb2 as pb
from private_weapon_stats import affixes, property_roll
from utils.res_loader import res


# The old server encoded the displayed value rather than the 0–100 rank.
_MAIN = {
    pb.EPropertyType_ExtHp: ("ext_hp", 1),
    pb.EPropertyType_MaxHPPercent: ("hp_percent", 100),
    pb.EPropertyType_ExtAttack: ("ext_attack", 1),
    pb.EPropertyType_AttackPercent: ("attack_percent", 100),
    pb.EPropertyType_ExtDefense: ("ext_defense", 1),
    pb.EPropertyType_DefensePercent: ("defense_percent", 100),
    pb.EPropertyType_CriticalRatio: ("critical_ratio", 100),
    pb.EPropertyType_CriticalDamagePercent: ("critical_damage_percent", 100),
    pb.EPropertyType_RecoverPercent: ("recover_percent", 100),
}


def _groups(rule):
    config = res.index("Armor", "armor_property").get(rule.get("armor_property_i_d"), {})
    return config.get("armor_property_group_info", ())


def roll(armor, rule, level):
    armor.property_index, group, armor.level = property_roll(_groups(rule), level)
    armor.main_property_type = random.choice(tuple(_MAIN))
    armor.main_property_val = random.randint(0, 100)
    del armor.random_property[:]
    affixes(armor, "Armor", group, random)


def repair(detail, player):
    if not detail.main_item.HasField("armor"):
        return False
    armor = detail.main_item.armor
    rule = res.index("Armor", "armor").get(armor.armor_id)
    spec = _MAIN.get(armor.main_property_type)
    if not rule or rule.get("item_i_d") != detail.main_item.item_id or not spec:
        return False
    groups = _groups(rule)
    picked = next(((index, group) for index, group in enumerate(groups, 1)
                   if group["min_level"] <= armor.level <= group["max_level"]), None)
    if picked is None:
        return False
    index, group = picked
    changed = index != armor.property_index
    armor.property_index = index

    suffix, scale = spec
    lower = group.get(f"min_{suffix}", 0) * scale
    upper = group.get(f"max_{suffix}", 0) * scale
    value = armor.main_property_val
    has_authored_affixes = any(group.get(f"random_property{slot}_i_d") for slot in range(1, 5))
    # A rank that also looks like a legacy value is only repaired if this is a
    # known sparse server item. Preserve valid native values where they overlap.
    sparse_legacy = (has_authored_affixes and not armor.random_property
                     and (value == 0 or int(lower) <= value <= int(upper)))
    if value > 100 or sparse_legacy:
        if value:
            rank = round(100 * (value - lower) / (upper - lower)) if upper > lower else 50
            armor.main_property_val = min(100, max(0, rank))
        if not armor.random_property:
            affixes(armor, "Armor", group,
                    random.Random(f"armor:{player}:{armor.instance_id}:{armor.armor_id}"))
        return True
    return changed
