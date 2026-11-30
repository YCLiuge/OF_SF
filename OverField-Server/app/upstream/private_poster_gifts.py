"""Open the six native random poster boxes shipped by the star shop."""
from collections import Counter
from secrets import choice

from proto import net_pb2 as pb
from utils.res_loader import res


POSTER_BOXES = frozenset((6025010, 6025030, 6025050, 6025070, 6025090, 6025110))


def roll_posters(box, level, quantity):
    # The other RewardPool groups for these boxes repeat entries from this list.
    # Each use grants one poster from this list, sampled independently per box.
    pool = res.index("Reward", "reward_item_pool").get(box, {})
    candidates = [row for row in pool.get("reward_item_pool_group", ())
                  if row.get("min_level_limit", 0) <= level <= row.get("max_level_limit", 0xffffffff)]
    items = res.index("Item", "item")
    posters = res.index("Poster", "poster")
    ids = [row["item_i_d"] for row in candidates]
    if not ids or len(ids) != len(set(ids)) or any(
        row.get("need_items") or row.get("item_min_count") != 1 or row.get("item_max_count") != 1
        or item not in posters or items.get(item, {}).get("new_bag_item_tag") != pb.EBagItemTag_Poster
        for item, row in zip(ids, candidates)
    ):
        return None
    return Counter(choice(ids) for _ in range(quantity))
