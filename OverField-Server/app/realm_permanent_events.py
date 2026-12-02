"""Native entrances that can coexist, and the few shared controls that need one edition."""
from datetime import datetime
from functools import lru_cache
import json

from realm_event_cycles import CN, DATA, date, stock_activities, stock_arcades, stamp


WINDOW = ("2020-01-01 00:00:00", "2099-12-31 23:59:59")
CLOSED = ("2000-01-01 00:00:00", "2000-01-01 00:00:01")
# These three panels are recharge campaigns. Their counters require a payment ledger.
RECHARGE = {4002, 260326023, 260430022}
# Both Steam catalogs share these ID/template pairs with the national server.
# Their sign rewards, quests, reward tables and wheel slots match the native definitions.
STEAM_SHARED = frozenset((2001,2002,2003,2013,2015,2016,2017,2018,260212100,260212101,260212102,260212103,
                          260212104,3001,3003,260212110,260212111,4001,4004,4008,4010,4011,5071,260815020,7001))


@lru_cache(maxsize=1)
def activities():
    return {r["i_d"]: r for r in json.loads((DATA / "Activity.json").read_bytes())["activity"]["datas"]}


def competition(group, editions, day, selected):
    ids = {r["i_d"] for r in editions}
    for aid in selected:
        if aid in ids:
            return aid
    series = stock_activities().get(group)
    when = datetime.combine(day, datetime.min.time(), CN)
    projected = series.rows_for(series.cycle(when)) if series else {}
    ordered = sorted((projected.get(r["i_d"], r) for r in editions), key=lambda r: r["opening_time"])
    # Some competitions leave several months between editions. Keep the most recent one accessible.
    return next((r["i_d"] for r in reversed(ordered) if date(r["opening_time"]).date() <= day), ordered[0]["i_d"])


def selected_events(settings, instant):
    now = stamp(instant)
    return tuple(r["id"] for r in settings.get("events", ()) if r["enabled"]
                 and (not r.get("opens_at") or r["opens_at"] <= now)
                 and (not r.get("closes_at") or now <= r["closes_at"]))


def current_arcade(instant):
    projected, _ = stock_arcades().project(instant)
    now = stamp(instant)
    return next((aid for aid,r in projected.items() if r["opening_time"] <= now <= r["closing_time"]), 0)


@lru_cache(maxsize=16)
def entrances(day, selected=(), arcade=0):
    rows = activities()
    enabled = {aid for aid, row in rows.items() if row.get("new_activity_type") in range(1, 14)
               and row["new_activity_type"] not in (5, 7) and aid not in RECHARGE}
    groups = {3: [], 9: [], "courtyard": [], "sakura": [], "festival": []}
    for aid in enabled:
        row = rows[aid]
        kind = row["new_activity_type"]
        if kind in (3, 9):
            groups[kind].append(row)
        elif aid in (5075, 260815130):
            groups["courtyard"].append(row)
        elif aid in (4001, 5082):
            groups["sakura"].append(row)
        elif kind == 12:
            groups["festival"].append(row)
    for group, editions in groups.items():
        if not editions:
            continue
        preferred = selected
        if group == "festival":
            dates = {rows[aid].get("opening_time") for aid in selected if rows[aid].get("new_activity_type") in (10, 11, 12)}
            preferred = tuple(r["i_d"] for r in editions if r["opening_time"] in dates)
        chosen = competition(group, editions, day, preferred)
        enabled.difference_update(r["i_d"] for r in editions if r["i_d"] != chosen)
        if group == "festival":
            enabled.difference_update(aid for aid, r in rows.items() if r.get("new_activity_type") in (10, 11)
                                      and r.get("opening_time") != rows[chosen]["opening_time"])
    # A closed historical edition must also disappear from a client with a stale live calendar.
    exclusive = {r["i_d"] for editions in groups.values() for r in editions}
    result = {aid: (WINDOW if aid in enabled else CLOSED) for aid, r in rows.items()
            if aid in enabled or aid in exclusive or r.get("new_activity_type") in (10, 11)}
    result[5087] = WINDOW if arcade == 12003 else CLOSED  # This page launches the New Year's Eve restaurant.
    return result


def legacy_plan(plan):
    """Translate to the stage and entrances understood by earlier national client relays."""
    import realm_plaza
    from realm_event_cycles import stock_themes, stock_arcades
    instant = datetime.now(CN)
    original = {k:v for k,v in plan.items() if k not in ("activity_mode","preferred_events","blessings")}
    def active_row(series, fallback):
        rows, _ = series.project(instant)
        return next((aid for aid, r in rows.items() if date(r["opening_time"]) <= instant <= date(r["closing_time"])), fallback)
    custom = realm_plaza.active(original, instant)
    theme = original["theme"] if custom else active_row(stock_themes(), 2)
    arcade = original["arcade"] if custom else active_row(stock_arcades(), 0)
    known = realm_plaza.PAGES.keys() | realm_plaza.wheel_editions().keys() | realm_plaza.photo_editions().keys()
    selected = tuple(original["activities"]) if custom else ()
    rows = entrances(instant.date(), selected + tuple(plan.get("preferred_events", ())), arcade)
    return {**({"blessings":plan["blessings"]} if "blessings" in plan else {}),
            "theme":theme, "arcade":arcade, "opens_at":WINDOW[0], "closes_at":WINDOW[1],
            "activities":sorted(aid for aid in known if rows.get(aid) == WINDOW)}
