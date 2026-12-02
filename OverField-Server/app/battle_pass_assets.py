"""Reopen the corresponding original PC pass shops alongside their activity dates."""
from datetime import datetime, timedelta
from functools import lru_cache
import json
import struct

from realm_events import DATA


# All three pinned national UnityFS layouts keep the same Shop TextAsset.
SHOP_SHEET = (405732, 140480)


@lru_cache(maxsize=1)
def _markets():
    passes = json.loads((DATA / "BattlePass.json").read_bytes())["battle_pass"]["datas"]
    boards = {row["i_d"]: row["shop_i_d"] for row in passes}
    activities = json.loads((DATA / "Activity.json").read_bytes())["activity"]["datas"]
    return {row["i_d"]: (boards[row["activity_i_d"]], row["opening_time"], row["closing_time"])
            for row in activities if row.get("new_activity_type") == 3 and row.get("activity_i_d") in boards
            and row.get("opening_time") and row.get("closing_time")}


def apply(node, sheets, activity_dates):
    from plaza_assets import _fields, edit_dates

    source = _markets()
    dates = {source[aid][0]: (*source[aid][1:], after) for aid, after in activity_dates.items() if aid in source}
    if not dates:
        return
    if any(len(date) != 19 or not date.isascii() for _, _, values in dates.values() for date in values):
        raise ValueError("Invalid native pass shop date width")
    offset, size = SHOP_SHEET
    if struct.unpack_from("<I", node, offset - 4)[0] != size:
        raise ValueError("Unexpected Shop TextAsset length")
    edit_dates(node, {**sheets, "Shop": SHOP_SHEET}, "Shop", 1, 5,
               {shop: after for shop, (_, _, after) in dates.items()})
    pools = next((begin, end) for field, begin, end in _fields(node, offset, offset + size) if field == 3)

    def replace(begin, end, field, before, after):
        header = bytes(((field << 3) | 2, 19))
        encoded = header + before.encode("ascii")
        pos = node.find(encoded, begin, end)
        if pos < 0 or node.find(encoded, pos + len(encoded), end) >= 0:
            raise ValueError("Unexpected original pass shop dates")
        node[pos + len(header):pos + len(encoded)] = after.encode("ascii")

    seen = set()
    for _, begin, end in _fields(node, *pools):
        field, shop, _ = next(_fields(node, begin, end))
        if field != 1 or shop not in dates:
            continue
        opened, closed, (start, finish) = dates[shop]
        if shop == 100100:
            # The February 2026 catalog publishes its offer one second after the pass.
            opened = (datetime.fromisoformat(opened) + timedelta(seconds=1)).isoformat(sep=" ")
            start = (datetime.fromisoformat(start) + timedelta(seconds=1)).isoformat(sep=" ")
        replace(begin, end, 10, opened, start)
        replace(begin, end, 11, closed, finish)
        seen.add(shop)
    if seen != dates.keys():
        raise ValueError("A native battle pass offer is missing from the PC catalog")
