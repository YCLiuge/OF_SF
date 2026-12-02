"""Recruitment identities and reward tables from the two verified Steam Windows bundles."""
from functools import lru_cache
import json
from pathlib import Path

from realm_event_cycles import DATA
from realm_gacha import FASHION
from client_build_catalog import STEAM_BASE as BASE, STEAM_NOVEMBER as NOVEMBER


def edition(resource_version, client_version=""):
    if resource_version in (BASE, NOVEMBER):
        return resource_version
    return BASE if client_version == BASE else None


@lru_cache(maxsize=1)
def catalog():
    raw = json.loads(Path(__file__).with_name("steam_recruit_catalog.json").read_bytes())
    groups = {}
    for key, members in raw["rewards"].items():
        rows = []
        for member in members:
            if isinstance(member, int):
                rows.append({"item_i_d": member})
            else:
                item, opening, closing = member
                row = {"item_i_d": item, "is_optional": True}
                if opening:
                    row.update(opening_time=opening, closing_time=closing)
                rows.append(row)
        groups[int(key)] = {"items": rows}
    return set(raw["base_banners"]), {int(k):v for k,v in raw["featured"].items()}, groups


@lru_cache(maxsize=1)
def national_equivalents():
    from realm_gacha import available
    _, featured, groups = catalog()
    by_character = {}
    national = {row["id"]:row for row in available()}
    original = json.loads((DATA / "Gacha.json").read_bytes())
    prizes = {row["i_d"]:row["items"] for row in original["reward_pool"]["datas"]}
    targets = {}
    for row in national.values():
        members = prizes[row["pity_group"]]
        if len(members) == 1:
            targets[row["id"]] = members[0]["item_i_d"]
            if 3000 <= row["id"] < 4000:
                by_character.setdefault(members[0]["item_i_d"], row["id"])
    aliases = {}
    for wire, group in featured.items():
        character = groups[group]["items"][0]["item_i_d"]
        aliases[wire] = wire if targets.get(wire) == character else by_character[character]
    return aliases


def pools(build, national):
    early, featured, groups = catalog()
    result = {}
    for wire in (1000, 2000, FASHION, *featured):
        if build == BASE and wire not in early:
            continue
        alias = national_equivalents().get(wire, wire)
        if alias not in national:
            continue
        pool = dict(national[alias], id=wire, native_id=alias, reward_groups=groups)
        if wire in featured:
            # Admin odds follow the matching explorer, while Steam keeps its own pool identifiers.
            from realm_gacha import _catalog
            national_group = _catalog()[alias]["pity_group"]
            pool["weights"] = {str(featured[wire]) if int(k) == national_group else k:v for k,v in pool["weights"].items()}
            pool["guarantee_group"] = featured[wire]
            if alias != wire:
                # Shared accounts must not transfer a different explorer's pity or history by numeric collision.
                pool["ledger_id"] = ledger(wire)
        result[wire] = pool
    return result


def ledger(wire):
    return wire if national_equivalents().get(wire, wire) == wire else 10_000_000 + wire
