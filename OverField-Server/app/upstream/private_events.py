"""Publish supported native activity pages and award the PC daily login dessert."""
from datetime import datetime, timedelta
from functools import lru_cache
import json

from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
import private_shop as shop
from realm_events import DAILY, NEWCOMER, WISH, SAKURA, SCHEMA
from realm_event_cycles import activity_calendars, activity_family, permanent_wheels
import realm_plaza
from utils import db

UNREAD_SETTINGS = object()  # None is a valid snapshot of an unconfigured realm.
SETTINGS_QUERY = "SELECT settings FROM authority.private_event_config WHERE id=1"

def setup():
    db.conn.execute("CREATE TABLE IF NOT EXISTS authority.private_event_config " + SCHEMA)
    import private_turntable
    private_turntable.setup()
    import private_regular_activity
    private_regular_activity.setup()
    import private_koi
    private_koi.setup()
    import private_sandbag
    private_sandbag.setup()
    import private_activity_gift
    private_activity_gift.setup()
    import private_referrals
    private_referrals.setup()


@lru_cache(maxsize=4)
def _decoded(raw):
    return json.loads(raw) if raw else {"events": []}


def raw_settings():
    row = db.conn.execute(SETTINGS_QUERY).fetchone()
    return row[0] if row else None


@lru_cache(maxsize=4)
def _overrides(raw, in_plaza, permanent_day=None, preferred=(), arcade=0, steam=False):
    data = _decoded(raw)
    result = {row["id"]: row for row in data["events"]}
    if in_plaza:
        plaza = data["plaza"]
        for aid in realm_plaza.controlled_activities(plaza["activities"]):
            result[aid] = {"enabled": aid in plaza["activities"], "opens_at": plaza["opens_at"],
                           "closes_at": plaza["closes_at"]}
    if permanent_day is not None:
        from realm_permanent_events import entrances, STEAM_SHARED, WINDOW
        from realm_event_cycles import date, stock_activities
        selected = tuple(data["plaza"]["activities"]) if in_plaza else ()
        since = date(data["permanent_since"]) if data.get("permanent_since") else None
        activities = res.index("Activity", "activity")
        for aid, interval in entrances(permanent_day, selected + preferred, arcade).items():
            if steam and aid not in STEAM_SHARED:
                continue
            previous = result.get(aid, {})
            result[aid] = {**previous, "enabled": interval == WINDOW,
                           "opens_at": interval[0], "closes_at": interval[1]}
            base = activities.get(aid)
            series = stock_activities().get(activity_family(base)) if base and since else None
            if series and aid in series.rows and not any(previous.get(k) for k in ("opens_at","closes_at")):
                cycle = series.cycle(since)
                if cycle:
                    result[aid]["_rotation"] = cycle
                    result[aid]["_rotation_start"] = series.rows_for(cycle)[aid]["opening_time"]
    return result


def settings(instant=None, *, raw=UNREAD_SETTINGS, session=None):
    if raw is UNREAD_SETTINGS:
        raw = raw_settings()
    instant = instant or shop.now()
    data = _decoded(raw)
    in_plaza = realm_plaza.active(data.get("plaza"), instant)
    if data.get("mode") == "permanent":
        from realm_permanent_events import current_arcade, selected_events
        arcade = data["plaza"]["arcade"] if in_plaza else current_arcade(instant)
        return _overrides(raw, in_plaza, instant.astimezone(shop.CN).date(), selected_events(data, instant), arcade,
                          bool(getattr(session,"steam_recruit",None)))
    return _overrides(raw, in_plaza)


def active_arcade():
    plaza = _decoded(raw_settings()).get("plaza")
    return plaza["arcade"] if realm_plaza.active(plaza, shop.now()) else None


_cycle_catalog = None


def effective(activity, instant, overrides):
    override = overrides.get(activity["i_d"])
    wheel = permanent_wheels().get(activity["i_d"])
    if wheel:
        if override and not override["enabled"]:
            return None
        return {**activity, "opening_time": wheel[0], "closing_time": wheel[1]}
    if override:
        if not override["enabled"]:
            return None
        if override["opens_at"] is not None or override["closes_at"] is not None:
            return {**activity, **{k:override[k] for k in ("_rotation","_rotation_start") if k in override},
                    **{column:override[field] for field, column in (
                ("opens_at", "opening_time"), ("closes_at", "closing_time")) if override[field] is not None}}
    group = activity_family(activity)
    if group is None or not all(activity.get(key) for key in ("opening_time", "closing_time")):
        return activity
    global _cycle_catalog
    source = res.index("Activity", "activity")
    if _cycle_catalog is None or _cycle_catalog[0] is not source:
        _cycle_catalog = source, activity_calendars(source.values())
    calendar = _cycle_catalog[1].get(group)
    if calendar and activity["i_d"] in calendar.rows:
        return calendar.rows_for(calendar.cycle(instant))[activity["i_d"]]
    return activity


def current(activity, instant, overrides):
    activity = effective(activity, instant, overrides)
    if activity is None:
        return None
    return activity if shop.in_window(activity, instant) else None


def _goals():
    daily = res.index("ActivityRegular", "activity_regular")[DAILY]
    return res.index("ActivityRegular", "activity_regular_pool")[daily["daily_pool_i_d"]]["activity_regular_pool_item"]


def _day(instant):
    # 国服「每日甜点」页面标为每日 05:00 刷新。
    return (instant - timedelta(hours=5)).date().isoformat()


def _claim_key(day, goal):
    return f"{DAILY}:{day}:{goal}"


def _notice_daily(session, day, activity):
    counts = pb.AchieveNotice(status=pb.StatusCode_OK)
    notice = pb.ActivityRegularDataNotice(status=pb.StatusCode_OK)
    entry = notice.info.add(activity_id=DAILY)
    for field, column in (("open_time", "opening_time"), ("close_time", "closing_time")):
        if activity.get(column):
            stamp = datetime.fromisoformat(activity[column]).replace(tzinfo=shop.CN)
            setattr(entry, field, int(stamp.timestamp() * 1000))
    for goal in _goals():
        aid = goal["achieve_i_d"]
        expected = res.index("Achieve", "achieve")[aid]
        if expected.get("new_achieve_condition") != 82 or expected.get("count_param") != 1:
            raise ValueError("Unsupported daily dessert condition")
        claimed = db.conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system=? AND key=?",
                                  (session.player_id, "daily_dessert", _claim_key(day, aid))).fetchone()
        entry.daily_achieve.add(achieve_id=aid, is_reward=bool(claimed))
        counts.achieves.add(achieve_id=aid, count=1)
    session.send(MsgId.AchieveNotice, counts, 0)
    session.send(MsgId.ActivityRegularDataNotice, notice, 0)


_calendars = {}


def _calendar(instant, overrides, returning):
    """Share the retail schedule until its next boundary. Player progress stays in refresh()."""
    from private_panel_quests import activity_dialogue
    activities = res.index("Activity", "activity")
    cached = _calendars.get(returning)
    if cached:
        source, settings_used, start, end, rows, fingerprint = cached
        if source is activities and settings_used is overrides and start <= instant < end:
            return end, rows, fingerprint

    rows = {}
    # Sign-in counts renew at 04:00, whereas the native dessert page specifies 05:00.
    midnight = instant.replace(hour=0, minute=0, second=0, microsecond=0)
    bounds = [midnight + timedelta(hours=hour) for hour in (4, 5, 28)]
    for activity in activities.values():
        aid = activity["i_d"]
        if (aid in (DAILY, NEWCOMER, WISH) or aid in SAKURA or activity.get("new_activity_type") in (1, 2, 3, 6, 12, 13)
                or activity.get("new_activity_type") in (8,9,10,11) or activity_dialogue(activity)
                or (aid in overrides and (aid in realm_plaza.PAGES or activity.get("new_activity_type") == 4))):
            row = effective(activity, instant, overrides)
            if row is None:
                continue
            for column, seconds in (("opening_time", 0), ("closing_time", 1)):
                value = row.get(column)
                if value:
                    bounds.append(datetime.fromisoformat(value).replace(tzinfo=shop.CN) + timedelta(seconds=seconds))
            if shop.in_window(row, instant) and (row.get("new_activity_type") != 11 or returning):
                rows[aid] = row
    # A persistent client receives changes on its next normal heartbeat, including the daily reset.
    day = _day(instant)
    sign_day = (instant - timedelta(hours=4)).date()
    fingerprint = (day, sign_day, tuple((aid, row.get("opening_time"), row.get("closing_time")) for aid, row in rows.items()),
                   tuple(sorted(overrides)))
    end = min(bound for bound in bounds if bound > instant)
    _calendars[returning] = activities, overrides, instant, end, rows, fingerprint
    return end, rows, fingerprint


def refresh(session, force=False, *, raw=UNREAD_SETTINGS):
    from private_battle_pass import refresh_progress, send
    import private_newcomer
    import private_referrals
    instant = shop.now()
    overrides = settings(instant, raw=raw, session=session)
    if (not force and getattr(session, "event_overrides", None) is overrides
            and getattr(session, "event_checked", instant) <= instant < getattr(session, "next_event_check", instant)):
        private_referrals.heartbeat(session,instant)
        refresh_progress(session, instant)
        import private_sandbag
        private_sandbag.heartbeat(session)
        private_newcomer.heartbeat(session, instant)
        return
    returning_until = private_referrals.touch(session.player_id,instant,force and not session.logged_in)
    returning = returning_until > instant.timestamp()
    end, rows, fingerprint = _calendar(instant, overrides, returning)
    session.event_overrides = overrides
    session.event_checked = instant
    session.next_event_check = min(end, datetime.fromtimestamp(returning_until, shop.CN)) if returning else end
    if not force and getattr(session, "event_calendar", None) == fingerprint:
        return
    before = getattr(session, "active_event_ids", set())
    closed = (before | set(overrides)) - rows.keys()
    for is_open, ids in ((False, closed), (True, rows.keys())):
        if ids:
            session.send(MsgId.ActivityChangeNotice, pb.ActivityChangeNotice(
                status=pb.StatusCode_OK, is_open=is_open, activity_id=sorted(ids)), 0)
    from private_activity_rewards import send_signs
    send_signs(session, instant, rows.values())
    from private_turntable import send as send_turntables
    send_turntables(session, rows.values())
    from private_sandbag import send as send_sandbags
    send_sandbags(session, rows.values())
    from private_activity_gift import send as send_gifts
    send_gifts(session, rows.values(), instant)
    import private_koi
    private_koi.send(session, rows.values(), instant)
    private_referrals.refresh(session,rows.values(),instant)
    if DAILY in rows:
        _notice_daily(session, _day(instant), rows[DAILY])
    import private_regular_activity
    session.regular_event_rows = tuple(r for r in rows.values() if private_regular_activity.eligible(r))
    private_regular_activity.send(session, session.regular_event_rows, instant)
    send(session, instant, rows.values())
    if NEWCOMER in rows:
        private_newcomer.update(session, instant, rows[NEWCOMER], force=True)
    session.active_event_ids = set(rows)
    session.event_calendar = fingerprint


def claim(session, req, rsp):
    from private_activity_rewards import _reward
    if req.activity_id == WISH:
        from private_battle_pass import wish_claim
        return wish_claim(session, req, rsp)
    if req.activity_id != DAILY:
        from private_regular_activity import claim as regular_claim
        return regular_claim(session, req, rsp)
    instant = shop.now()
    activity = current(res.index("Activity", "activity")[DAILY], instant, settings(instant))
    if activity is None:
        return pb.StatusCode_Activity_Close
    goal = next((row for row in _goals() if row["achieve_i_d"] == req.param), None)
    # UIActivitySystem.GetPoolType returns 1 for a goal in the daily pool.
    if req.pool_type != 1 or goal is None:
        return pb.StatusCode_BAD_REQ
    amounts = {r["item_i_d"]: r["item_num"] for r in goal["activity_regular_pool_reward_item"]}
    day = _day(instant)
    rsp.param, rsp.pool_type = req.param, req.pool_type
    status = _reward(session, "daily_dessert", _claim_key(day, req.param), amounts, rsp)
    if status not in (pb.StatusCode_OK, pb.StatusCode_REPEAT_GET_REWARD):
        return status
    # A retry may follow a lost reply or a stale activity page. The existing
    # receipt guarantees the rewards were granted, so refresh the claimed state.
    _notice_daily(session, day, activity)
    return pb.StatusCode_OK


def use_potion(session, req, rsp):
    cfg = res.index("Item", "item")[req.item_id]
    currency = 10 if cfg["new_bag_item_tag"] == pb.EBagItemTag_Vitality else 11
    stock = shop.balance(session.player_id, req.item_id)
    if req.choose_item_id:
        return pb.StatusCode_BAD_REQ
    if not stock or stock.main_item.base_item.num < req.num:
        return pb.StatusCode_ITEM_NOT_ENOUGH
    amount = cfg["relate_i_d"] * req.num
    old = shop.balance(session.player_id, currency)
    if amount + (old.main_item.base_item.num if old else 0) > 0xffffffff:
        return pb.StatusCode_BAD_REQ
    notice = pb.PackNotice(status=pb.StatusCode_OK)
    stock.main_item.base_item.num -= req.num
    db.set_item_detail(session.player_id, stock.SerializeToString(), req.item_id)
    notice.items.add().CopyFrom(stock)
    shop.award(session.player_id, {currency: amount}, rsp, notice)
    session.send(MsgId.PackNotice, notice, 0)
    from private_newcomer import record
    record(session, 146 if currency == 10 else 147)
    return pb.StatusCode_OK
