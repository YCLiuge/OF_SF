"""Resolve inventory and storefront gifts from the original reward tables."""
from collections import Counter
from random import SystemRandom

from private_poster_gifts import POSTER_BOXES, roll_posters
from utils import db
from utils.res_loader import res


RANDOM_BAGS = frozenset({
    6000040,  # Modern Alley furniture
    6000090,  # Standard recruitment SSR
    6000150,  # Candy blind box
    6020330,  # Sakura summer star stones
    6020910, 6020930, 6020960, 6020980,  # Single furniture boxes
})
# Purchased wrappers are issued as the inner box by the shop. Old saves can also
# contain the wrapper itself, whose description promises the same single opening.
INVENTORY_WRAPPERS = frozenset({
    6020820, 6020920, 6020950,
    6025000, 6025020, 6025040, 6025060, 6025080, 6025100,
})
BOSS_RUSH_BAGS = frozenset({6022010, 6022050})
random = SystemRandom()


def reward_candidates(template, level, world):
    """Follow the selected world pool and return the eligible rows of each child pool."""
    maps = res.index("Reward", "world_level_pool").get(template, {}).get("world_level_pool_group", ())
    pools = [row["pool_i_d"] for row in maps if row.get("world_level", 0) == world]
    if maps and not pools:
        pools = [row["pool_i_d"] for row in maps if not row.get("world_level")]
        if not pools:
            return None
    groups = res.index("Reward", "reward_pool")
    leaves = res.index("Reward", "reward_item_pool")
    candidates = []
    for pool in pools or [template]:
        children = groups.get(pool, {}).get("reward_pool_group", ())
        if not children:
            return None
        for child in children:
            entries = leaves.get(child["reward_pool_group_i_d"], {}).get("reward_item_pool_group", ())
            selected = []
            for row in entries:
                if row.get("min_level_limit", 0) <= level <= row.get("max_level_limit", 0xffffffff):
                    if row not in selected:
                        selected.append(row)
            if not selected:
                return None
            candidates.append(tuple(selected))
    return tuple(candidates)


def _bag_groups(bag, level, world):
    pools = []
    for group in bag.get("gift_bag_group", ()):
        rows = reward_candidates(group["reward_pool_group_i_d"], level, world)
        if not rows:
            return None
        pools.extend(rows)
    return pools


def _counts(row):
    return row.get("item_min_count", 1), row.get("item_max_count", 1)


def _fixed_amounts(groups):
    amounts = Counter()
    for rows in groups or ():
        if len(rows) != 1:
            return None
        row = rows[0]
        low, high = _counts(row)
        if row.get("need_items") or low != high or low <= 0:
            return None
        amounts[row["item_i_d"]] += low
    return amounts or None


def fixed_shop_gift(player, item, level):
    world = db.get_players_info(player, "world_level")[0]
    bag = res.index("GiftBag", "gift_bag").get(item)
    if not bag or level < bag.get("player_lv", 1) or inventory_gift(item):
        return None
    return _fixed_amounts(_bag_groups(bag, level, world))


def inventory_gift(item):
    bag = res.index("GiftBag", "gift_bag").get(item, {})
    return (item in RANDOM_BAGS or item in POSTER_BOXES or item in BOSS_RUSH_BAGS
            or item in (6000080, 6010100) or bool(bag.get("new_special_gift_bag")))


def gift_amounts(player, item, level, quantity, choice=0):
    world = db.get_players_info(player, "world_level")[0]
    bag = res.index("GiftBag", "gift_bag").get(item)
    if not bag or level < bag.get("player_lv", 1):
        return None
    if item in POSTER_BOXES:
        return None if choice else roll_posters(item, level, quantity)
    groups = _bag_groups(bag, level, world)
    if not groups:
        return None
    if item in INVENTORY_WRAPPERS:
        box = _fixed_amounts(groups)
        if not box or len(box) != 1:
            return None
        inner, count = next(iter(box.items()))
        if inner not in RANDOM_BAGS and inner not in POSTER_BOXES:
            return None
        return gift_amounts(player, inner, level, count * quantity, choice)
    if bag.get("new_special_gift_bag"):
        options = _fixed_amounts(groups)
        return Counter({choice: options[choice] * quantity}) if options and choice in options else None
    if choice:
        return None
    # The first pool is the full draw list for these boxes. The other pools
    # repeat individual entries for display. The original client has no weights
    # for these lists, so the private realm samples their candidates uniformly.
    if item in RANDOM_BAGS:
        groups = groups[:1]
    elif any(len(rows) != 1 for rows in groups):
        return None
    awards = Counter()
    for rows in groups:
        if any(row.get("need_items") or not (0 < _counts(row)[0] <= _counts(row)[1]) for row in rows):
            return None
        if len(rows) == 1:
            row = rows[0]
            low, high = _counts(row)
            number = low * quantity if low == high else sum(random.randint(low, high) for _ in range(quantity))
            awards[row["item_i_d"]] += number
        else:
            for _ in range(quantity):
                row = random.choice(rows)
                low, high = _counts(row)
                awards[row["item_i_d"]] += low if low == high else random.randint(low, high)
    return awards
