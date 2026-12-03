"""Native pass progress and anniversary wishes for the private realm."""
from datetime import datetime, timedelta
from time import monotonic

from network.msg_id import MsgId
from proto import net_pb2 as pb
from private_activity_rewards import _reward
from private_gameplay_transaction import run
import private_events
import private_shop as shop
from realm_event_cycles import scope
from utils import db
from utils.res_loader import res


WISH = 260326131
# Value 1 records purchases that already paid the entire premium track.
LEGACY_PREPAID = 1
LEVEL_GATED_PURCHASE = 2


def _read(player, ns, key, default=0):
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns=? AND k=?",
                          (player, ns, str(key))).fetchone()
    return row[0] if row else default


def _write(player, ns, key, value):
    db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,?,?,?)", (player, ns, str(key), value))


def _claim_keys(player, ns, season=None):
    query = "SELECT key FROM claimed_rewards WHERE player_id=? AND system=?"
    params = (player, ns)
    if season is not None:
        # Adjacent delimiters bound the exact season's indexed keys, even for
        # accounts with years of archived quest and level receipts.
        query += " AND key>=? AND key<?"
        params += (f"{season}:", f"{season};")
    return {k for k, in db.conn.execute(query, params)}


def _open(activity_id, kind, instant):
    rows = res.index("Activity", "activity")
    row = rows.get(activity_id)
    overrides = private_events.settings(instant)
    if (row is None or row.get("new_activity_type") != kind) and kind == 3:
        # Some retail dialogs send the template ID rather than the dated activity ID.
        matches = [r for r in rows.values() if r.get("activity_i_d") == activity_id and r.get("new_activity_type") == kind]
        if not matches:
            return None, pb.StatusCode_CFG_NOT_FOUND
        active = [opened for candidate in matches if (opened := private_events.current(candidate, instant, overrides))]
        return (active[0], pb.StatusCode_OK) if len(active) == 1 else (None, pb.StatusCode_Activity_Close)
    if not row or row.get("new_activity_type") != kind:
        return None, pb.StatusCode_CFG_NOT_FOUND
    current = private_events.current(row, instant, overrides)
    return current, pb.StatusCode_OK if current else pb.StatusCode_Activity_Close


def _template(row):
    return res.index("BattlePass", "battle_pass").get(row.get("activity_i_d", row["i_d"]))


def active_seasons(instant, *, overrides=None):
    if overrides is None:
        overrides = private_events.settings(instant)
    return [current for row in res.index("Activity", "activity").values()
            if row.get("new_activity_type") == 3 and _template(row)
            and (current := private_events.current(row, instant, overrides))]


def shop_season(shop_id, instant):
    template = next((row for row in res.index("BattlePass", "battle_pass").values()
                     if row.get("shop_i_d") == shop_id), None)
    if not template:
        return None, None
    rows = [row for row in active_seasons(instant) if _template(row) == template]
    return template, rows[0] if len(rows) == 1 else None


def rotation_key(row):
    return row.get("_rotation_start",row["opening_time"]).replace("-", "").replace(" ", "").replace(":", "") if row and row.get("_rotation") else ""


def season_key(row, template_id=None):
    ident = row["i_d"] if template_id is None else template_id
    key = rotation_key(row)
    return f"{ident}@{key}" if key else str(ident)


def payment_key(row, template):
    return season_key(row, template["i_d"]) if row else str(template["i_d"])


def _open_pass(request, instant):
    row, status = _open(request.activity_battle_pass_id, 3, instant)
    template = _template(row) if row else None
    return row, template, status if not row or template else pb.StatusCode_CFG_NOT_FOUND


def _stamps(info, row):
    info.activity_id = row["i_d"]
    for field, key in (("open_time", "opening_time"), ("close_time", "closing_time")):
        if row.get(key):
            when = datetime.fromisoformat(row[key]).replace(tzinfo=shop.CN)
            setattr(info, field, int(when.timestamp() * 1000))


def _period(instant):
    day = (instant.astimezone(shop.CN) - timedelta(hours=4)).date()
    return day.isoformat(), (day - timedelta(days=day.weekday())).isoformat()


def record_goal(session, condition, amount, *, instant=None):
    # Keep daily clears and weekly spending in their own period, even before
    # the player opens the pass or when an achievement counter has capped.
    period = _period(instant or shop.now())[0 if condition == 116 else 1]
    key = f"{condition}:{period}"
    db.conn.execute("""INSERT INTO player_kv VALUES(?,'pass_period_count',?,?)
        ON CONFLICT(player_id,ns,k) DO UPDATE SET v=CAST(v AS INTEGER)+excluded.v""",
                    (session.player_id, key, amount))


def _goals(template, instant):
    day, week = _period(instant)
    groups = res.index("BattlePass", "battle_pass_queset")
    for kind, field, period in (("day", "daily_achieve_reward_lst", day),
                                ("week", "weekly_achieve_reward_lst", week),
                                ("season", "season_achieve_reward_lst", "season")):
        group = groups.get(template.get(kind + "_quest_i_d"), {})
        for goal in group.get("battle_pass_queset_item", ()):
            yield goal, field, period


def _season_draws(player, row, instant, limit):
    start = datetime.fromisoformat(row["opening_time"]).replace(tzinfo=shop.CN).timestamp() if row.get("opening_time") else 0
    # Once the highest visible threshold is met, older draws cannot affect this response.
    return db.conn.execute("""SELECT COUNT(*) FROM (
        SELECT 1 FROM gacha_record WHERE player_id=? AND gacha_time BETWEEN ? AND ? LIMIT ?
        )""", (player, int(start), int(instant.timestamp()), limit)).fetchone()[0]


def _progress(player, row, goal, period, instant, season_draws=None):
    aid, key = season_key(row), goal["achieve_i_d"]
    rule = res.index("Achieve", "achieve")[key]
    limit = rule["count_param"]
    condition = rule.get("new_achieve_condition")
    if condition == 82 and limit == 1:  # National daily login condition.
        return 1
    if condition == 38 and period == "season":  # The realm keeps timestamped recruit history.
        if season_draws is None:
            return _season_draws(player, row, instant, limit)
        return min(limit, season_draws)
    if condition in (85, 116):
        return min(limit, _read(player, "pass_period_count", f"{condition}:{period}"))
    raw = db.get_achieve(player, key)
    count = pb.Achieve.FromString(raw).count if raw else 0
    baseline_key = f"{aid}:{key}:{period}"
    baseline = _read(player, "pass_goal_base", baseline_key, None)
    if baseline is None:
        _write(player, "pass_goal_base", baseline_key, count)
        baseline = count
    return min(limit, max(0, count - baseline))


def _level(template, total):
    level, remaining = 0, total
    for tier in template["battle_pass_level_ups"]:
        if remaining < tier["exp"]:
            break
        remaining -= tier["exp"]
        level = tier["level"]
    return level, remaining


def _max_total(template):
    return sum(tier["exp"] for tier in template["battle_pass_level_ups"])


def _pass_info(session, notice, row, template, instant):
    player, aid = session.player_id, season_key(row)
    info = notice.info.add()
    _stamps(info, row)
    info.total_exp = _read(player, "pass_xp", aid)
    info.level, info.current_exp = _level(template, info.total_exp)
    info.week_exp = _read(player, "pass_week_xp", f"{aid}:{_period(instant)[1]}")
    purchase = _read(player, "private_pass", payment_key(row, template))
    info.has_buy = bool(purchase or _read(player, "pass_card", aid))
    keys = _claim_keys(player, "pass_level", aid)
    for tier in template["battle_pass_level_ups"]:
        level = tier["level"]
        if f"{aid}:{level}:free" in keys:
            info.free_lv_reward_lst.append(level)
        if (purchase == LEGACY_PREPAID and len(tier.get("battle_pass_reward", ())) > 1
                or f"{aid}:{level}:paid" in keys):
            info.payment_lv_reward_lst.append(level)
    claims = _claim_keys(player, "pass_goal", aid)
    goals = list(_goals(template, instant))
    rules = res.index("Achieve", "achieve")
    season_rules = (rules[goal["achieve_i_d"]] for goal, _, period in goals if period == "season")
    draw_limit = max((rule["count_param"] for rule in season_rules if rule.get("new_achieve_condition") == 38), default=0)
    season_draws = _season_draws(player, row, instant, draw_limit) if draw_limit else 0
    for goal, field, period in goals:
        key = goal["achieve_i_d"]
        if f"{aid}:{key}:{period}" in claims:
            getattr(info, field).append(key)
        notice.quest_info_lst.add(achieve_id=key, count=_progress(player, row, goal, period, instant, season_draws))


def _wish_goal(row):
    regular = res.index("ActivityRegular", "activity_regular")[row["activity_i_d"]]
    pool = res.index("ActivityRegular", "activity_regular_pool")[regular["pool_i_d"]]
    return pool["activity_regular_pool_item"][0]


def _wish_days(player, row, target, instant):
    aid = scope(row)
    day = (instant.astimezone(shop.CN) - timedelta(hours=4)).date().toordinal()
    db.conn.execute("INSERT OR IGNORE INTO private_login_days VALUES(?,?,?,?,?)",
                    (player, aid, day, 1, int(instant.timestamp()*1000)))
    db.conn.execute("UPDATE private_login_days SET last_day=?,days=min(days+1,?) WHERE player=? AND activity=? AND last_day<?",
                    (day, target, player, aid, day))
    return db.conn.execute("SELECT days FROM private_login_days WHERE player=? AND activity=?", (player, aid)).fetchone()[0]


def _wish_info(session, row, instant):
    goal = _wish_goal(row)
    key = goal["achieve_i_d"]
    target = res.index("Achieve", "achieve")[key]["count_param"]
    days = _wish_days(session.player_id, row, target, instant)
    progress = pb.AchieveNotice(status=pb.StatusCode_OK)
    progress.achieves.add(achieve_id=key, count=days)
    session.send(MsgId.AchieveNotice, progress, 0)
    msg = pb.ActivityRegularDataNotice(status=pb.StatusCode_OK)
    entry = msg.info.add()
    _stamps(entry, row)
    active_key = scope(row)
    entry.param1 = bool(_read(session.player_id, "wish_txt", active_key))
    entry.pool_achieve.add(achieve_id=key, is_reward=str(active_key) in _claim_keys(session.player_id, "wish_days"))
    session.send(MsgId.ActivityRegularDataNotice, msg, 0)


def send(session, instant, rows):
    notice = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
    active = []
    for row in rows:
        if row["i_d"] == WISH:
            _wish_info(session, row, instant)
        elif row.get("new_activity_type") == 3:
            template = _template(row)
            if template:
                _pass_info(session, notice, row, template, instant)
                active.append(row)
    session.pass_calendar_rows = active
    session.pass_progress_check = 0
    session.pass_progress_token = _progress_token(session.player_id, active, instant) if active else None
    if notice.info:
        session.send(MsgId.ActivityBattlePassInfoNotice, notice, 0)


def _progress_token(player, rows, instant):
    goals = sorted({goal["achieve_i_d"] for row in rows for goal, _, _ in _goals(_template(row), instant)})
    markers = ",".join("?" for _ in goals)
    saved = tuple(db.conn.execute(f"SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=? AND achieve_id IN ({markers}) ORDER BY achieve_id",
                                  (player, *goals)))
    dungeons = tuple(db.conn.execute("SELECT dungeon_id,dungeon_blob FROM dungeons WHERE player_id=? ORDER BY dungeon_id", (player,)))
    last_draw = db.conn.execute("SELECT max(id) FROM gacha_record WHERE player_id=?", (player,)).fetchone()[0]
    premium = tuple((_read(player, "private_pass", payment_key(row, _template(row))), _read(player, "pass_card", season_key(row)))
                    for row in rows)
    return saved, dungeons, last_draw, premium


def refresh_progress(session, instant):
    rows = getattr(session, "pass_calendar_rows", ())
    current = monotonic()
    if not rows or current < getattr(session, "pass_progress_check", 0):
        return
    session.pass_progress_check = current + 15
    token = _progress_token(session.player_id, rows, instant)
    if token == session.pass_progress_token:
        return
    session.pass_progress_token = token
    notice = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
    for row in rows:
        _pass_info(session, notice, row, _template(row), instant)
    session.send(MsgId.ActivityBattlePassInfoNotice, notice, 0)


def _grant_levels(session, rsp, rewards):
    def settle(session, entries, reply, pending):
        items = res.index("Item", "item")
        for key, reward in entries:
            item, quantity = reward["item_i_d"], reward["item_num"]
            if item not in items or quantity <= 0:
                return pb.StatusCode_CFG_NOT_FOUND
            if db.conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",
                               (session.player_id, "pass_level", key)).rowcount:
                pending.grant({item: quantity}, reply.rewards)
        return pb.StatusCode_OK if reply.rewards else pb.StatusCode_BattlePass_LvRewarded

    try:
        return run(session, rewards, rsp, settle)
    except (shop.UnsupportedGoods, ValueError):
        return pb.StatusCode_CFG_NOT_FOUND


def level_reward(session, req, rsp):
    instant = shop.now()
    row, template, status = _open_pass(req, instant)
    if status != pb.StatusCode_OK:
        return status
    player, aid = session.player_id, season_key(row)
    level, _ = _level(template, _read(player, "pass_xp", aid))
    tiers = template["battle_pass_level_ups"]
    purchase = _read(player, "private_pass", payment_key(row, template))
    prepaid = purchase == LEGACY_PREPAID
    activated = not prepaid and bool(purchase or _read(player, "pass_card", aid))
    if req.level:
        tier = next((t for t in tiers if t["level"] == req.level), None)
        if not tier:
            return pb.StatusCode_CFG_NOT_FOUND
        if not req.is_get_free_reward and not activated:
            return pb.StatusCode_BattlePass_LvRewarded if prepaid else pb.StatusCode_BattlePass_Not_Buy
        if level < req.level:
            return pb.StatusCode_BattlePass_LevelLimit
        track = 0 if req.is_get_free_reward else 1
        entries = tier.get("battle_pass_reward", ())
        if track >= len(entries):
            return pb.StatusCode_CFG_NOT_FOUND
        key = f"{aid}:{req.level}:{'free' if track == 0 else 'paid'}"
        return _grant_levels(session, rsp, [(key, entries[track])])

    keys = _claim_keys(player, "pass_level", aid)
    earned = []
    # The retail one-click request sends level=0 and covers both eligible tracks.
    for tier in tiers:
        if tier["level"] > level:
            break
        for track, reward in zip(("free", "paid") if activated else ("free",), tier.get("battle_pass_reward", ())):
            key = f"{aid}:{tier['level']}:{track}"
            if key not in keys:
                earned.append((key, reward))
    if earned:
        status = _grant_levels(session, rsp, earned)
        if status != pb.StatusCode_OK:
            return status
    notice = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
    _pass_info(session, notice, row, template, instant)
    session.send(MsgId.ActivityBattlePassInfoNotice, notice, 0)
    return pb.StatusCode_OK


def quest_reward(session, req, rsp):
    instant = shop.now()
    row, template, status = _open_pass(req, instant)
    if status != pb.StatusCode_OK:
        return status
    player, aid = session.player_id, season_key(row)
    matches = [(goal, period) for goal, _, period in _goals(template, instant)
               if not req.achieve_id or goal["achieve_i_d"] == req.achieve_id]
    if req.achieve_id and not matches:
        return pb.StatusCode_CFG_NOT_FOUND
    total = _read(player, "pass_xp", aid)
    week_key = f"{aid}:{_period(instant)[1]}"
    week = _read(player, "pass_week_xp", week_key)
    max_total = _max_total(template)
    max_week = template["max_exp"]
    keys = _claim_keys(player, "pass_goal", aid)
    rules = res.index("Achieve", "achieve")
    draw_limit = max((rules[g["achieve_i_d"]]["count_param"] for g, p in matches
                      if p == "season" and rules[g["achieve_i_d"]].get("new_achieve_condition") == 38), default=0)
    draws = _season_draws(player, row, instant, draw_limit) if draw_limit else 0
    added = 0
    for goal, period in matches:
        goal_id = goal["achieve_i_d"]
        key = f"{aid}:{goal_id}:{period}"
        if key in keys:
            if req.achieve_id:
                return pb.StatusCode_BattlePass_QuestRewarded
            continue
        if _progress(player, row, goal, period, instant, draws) < rules[goal_id]["count_param"]:
            if req.achieve_id:
                return pb.StatusCode_FAIL
            continue
        exp = min(goal["exp"], max_week - week - added, max_total - total - added)
        if exp <= 0:
            if req.achieve_id:
                return pb.StatusCode_BattlePass_MaxLevel if total >= max_total else pb.StatusCode_FAIL
            break
        if db.conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",
                           (player, "pass_goal", key)).rowcount:
            added += exp
        elif req.achieve_id:
            return pb.StatusCode_BattlePass_QuestRewarded
        if req.achieve_id:
            break
    if added:
        _write(player, "pass_xp", aid, total + added)
        _write(player, "pass_week_xp", week_key, week + added)
    rsp.add_exp, rsp.current_total_exp, rsp.current_week_exp = added, total + added, week + added
    rsp.current_lv, rsp.current_exp = _level(template, total + added)
    if not req.achieve_id:
        notice = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
        _pass_info(session, notice, row, template, instant)
        session.send(MsgId.ActivityBattlePassInfoNotice, notice, 0)
    return pb.StatusCode_OK


def buy_exp(session, req, rsp):
    row, template, status = _open_pass(req, shop.now())
    if status != pb.StatusCode_OK:
        return status
    player, aid = session.player_id, season_key(row)
    total = _read(player, "pass_xp", aid)
    maximum = _max_total(template)
    if total >= maximum:
        return pb.StatusCode_BattlePass_MaxLevel
    config = next(r for r in res["GlobalConfig"]["config"]["datas"] if r.get("key") == "BattlePass_BuyExp_Currency")
    item, cost, exp = map(int, config["values"][0].split(":"))
    purse = shop.balance(player, item)
    if not purse or purse.main_item.WhichOneof("item") != "base_item" or purse.main_item.base_item.num < cost:
        return pb.StatusCode_ITEM_NOT_ENOUGH
    purse.main_item.base_item.num -= cost
    db.set_item_detail(player, purse.SerializeToString(), item)
    total = min(total + exp, maximum)
    _write(player, "pass_xp", aid, total)
    rsp.activity_battle_pass_id, rsp.total_exp = req.activity_battle_pass_id, total
    rsp.battle_pass_lv, rsp.current_exp = _level(template, total)
    pack = pb.PackNotice(status=pb.StatusCode_OK)
    pack.items.add().CopyFrom(purse)
    session.send(MsgId.PackNotice, pack, 0)
    return pb.StatusCode_OK


def wish_text(session, req, rsp):
    instant = shop.now()
    if req.activity_id != WISH:
        return pb.StatusCode_CFG_NOT_FOUND
    row, status = _open(WISH, 4, instant)
    if not row:
        return status
    if not req.txt.strip() or len(req.txt.encode("utf8")) > 1024 or any(ord(c) < 32 for c in req.txt):
        return pb.StatusCode_BAD_REQ
    _write(session.player_id, "wish_txt", scope(row), req.txt)
    rsp.activity_id, rsp.txt = WISH, req.txt
    _wish_info(session, row, instant)
    return pb.StatusCode_OK


def wish_claim(session, req, rsp):
    instant = shop.now()
    if req.activity_id != WISH:
        return pb.StatusCode_CFG_NOT_FOUND
    row, status = _open(WISH, 4, instant)
    if not row:
        return status
    goal = _wish_goal(row)
    if req.pool_type != 3 or req.param != goal["achieve_i_d"]:
        return pb.StatusCode_BAD_REQ
    target = res.index("Achieve", "achieve")[req.param]["count_param"]
    if _wish_days(session.player_id, row, target, instant) < target:
        return pb.StatusCode_FAIL
    rsp.param, rsp.pool_type = req.param, req.pool_type
    amounts = {r["item_i_d"]: r["item_num"] for r in goal["activity_regular_pool_reward_item"]}
    return _reward(session, "wish_days", scope(row), amounts, rsp)
