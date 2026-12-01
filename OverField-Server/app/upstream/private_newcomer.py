"""The PC newcomer page uses actual achievement counts and a bit per claimed milestone."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
import time

from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
import private_shop as shop
from private_gameplay_transaction import run as gameplay_write
from realm_events import NEWCOMER
from utils import db


_task_rules = None
_craft_types = {46: pb.LIFE_TYPE_Handicraft, 47: pb.LIFE_TYPE_Making, 48: pb.LIFE_TYPE_Sewing}


def tasks():
    return res.index("ActivityQuest", "activity_quest")[NEWCOMER]["activity_quest_achieve_items"]


def _rules():
    global _task_rules
    entries = tasks()
    definitions = res.index("Achieve", "achieve")
    if _task_rules is None or _task_rules[0] is not entries or _task_rules[1] is not definitions:
        ordered = []
        by_condition = {}
        for task in entries:
            key = task["achieve_i_d"]
            rule = definitions[key]
            kind = rule["new_achieve_condition"]
            params = tuple(rule.get("param", ()))
            target = rule["count_param"]
            ordered.append((key, kind, params, target))
            by_condition.setdefault(kind, []).append((key, params, target))
        _task_rules = entries, definitions, (ordered, by_condition)
    return _task_rules[2]


def tiers():
    target = res.index("ActivityQuest", "activity_quest")[NEWCOMER]["activity_quest_reward_i_d"]
    return res.index("ActivityQuest", "activity_quest_reward")[target]["activity_quest_reward_item"]


def _age(player, instant, row):
    timestamp = db.get_players_info(player, "create_time")[0]
    created = datetime.fromtimestamp(timestamp, shop.CN)
    if row.get("opening_time"):
        created = max(created, datetime.fromisoformat(row["opening_time"]).replace(tzinfo=shop.CN))
    # The private realm's daily activity clock turns over at 05:00 China Standard Time.
    cutoff = timedelta(hours=5)
    day = ((instant - cutoff).date() - (created - cutoff).date()).days + 1
    return min(7, max(1, day))


@dataclass(slots=True)
class _ProgressSnapshot:
    rules: list
    achievements: list
    needed: set
    quest_ids: tuple
    sources: tuple
    counts: dict


def _sources(player, ordered, needed, quest_ids):
    team_size = pulls = 0
    roster, crafts = (), {}
    if 135 in needed:
        team = db.get_players_info(player, "team")[0] or ()
        team_size = len({char for char in team if char})
    if 79 in needed or 120 in needed:
        roster = db.get_characters(player)
    if 38 in needed:
        max_pulls = max(target for _, kind, _, target in ordered if kind == 38)
        pulls = db.conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM gacha_record WHERE player_id=? LIMIT ?)",
                                (player, max_pulls)).fetchone()[0]
    if not needed.isdisjoint(_craft_types):
        totals = db.conn.execute("""SELECT CAST(substr(k,1,instr(k,':')-1) AS INTEGER),SUM(CAST(v AS INTEGER))
                                     FROM player_kv WHERE player_id=? AND ns='life_book' GROUP BY 1""", (player,))
        crafts = {kind: count for kind, count in totals if kind in _craft_types.values()}
    finished = {}
    for quest in quest_ids:
        blob = db.get_quest(player, quest)
        finished[quest] = int(bool(blob) and pb.Quest.FromString(blob).status == pb.QuestStatus_Finish)
    return team_size, roster, pulls, crafts, finished


def _counts(player, session=None):
    ordered, _ = _rules()
    rows = db.conn.execute(
        "SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=? AND achieve_id BETWEEN 80100101 AND 80100710",
        (player,)).fetchall()
    previous = getattr(session, "newcomer_snapshot", None)
    same_goals = previous is not None and previous.rules is ordered and previous.achievements == rows
    if same_goals:
        needed, quest_ids = previous.needed, previous.quest_ids
    else:
        stored = {key: pb.Achieve.FromString(blob).count for key, blob in rows}
        pending = [(kind, params) for key, kind, params, target in ordered if stored.get(key, 0) < target]
        needed = {kind for kind, _ in pending}
        quest_ids = tuple(dict.fromkeys(params[0] for kind, params in pending if kind == 136))
    sources = _sources(player, ordered, needed, quest_ids)
    if same_goals:
        if previous.sources == sources:
            return previous.counts
        # Read-only snapshots already hold these same saved counts at their display ceilings.
        stored = previous.counts.copy()
    team_size, roster, pulls, crafts, finished = sources
    characters = [pb.Character.FromString(blob) for blob in roster]
    changed = False
    for key, kind, params, target in ordered:
        before = stored.get(key, 0)
        if before >= target:
            stored[key] = target
            continue
        derived = 0
        if kind == 79:
            derived = sum(c.level >= params[0] for c in characters)
        elif kind == 120:
            derived = sum(c.star >= params[0] for c in characters)
        elif kind == 135:
            derived = team_size
        elif kind == 38:
            derived = pulls
        elif kind in _craft_types:
            derived = crafts.get(_craft_types[kind], 0)
        elif kind == 136:
            derived = finished[params[0]]
        current = min(target, max(before, derived))
        if current > before:
            changed = True
            db.set_achieve(player, key, pb.Achieve(achieve_id=key, count=current).SerializeToString())
        stored[key] = current
    if session is not None:
        # A rollback can undo a newly derived achievement. Reuse only read-only results.
        cacheable = (not changed and len(rows) <= 128 and len(roster) <= 128
                     and sum(len(blob) for _, blob in rows) + sum(map(len, roster)) <= 16 * 1024)
        session.newcomer_snapshot = _ProgressSnapshot(ordered, rows, needed, quest_ids, sources, stored) if cacheable else None
    return stored


def record(session, condition, params=()):
    """Record a successful gameplay transition; repeated no-op requests never reach the call sites."""
    if condition in (127,129,156):
        from private_bless_tasks import record as prayer
        if condition==156:prayer(session,74,only=522002)
        else:prayer(session,condition)
    changes = pb.AchieveNotice(status=pb.StatusCode_OK)
    _, by_condition = _rules()
    for key, expected, target in by_condition.get(condition, ()):
        if expected != params:
            continue
        raw = db.get_achieve(session.player_id, key)
        before = pb.Achieve.FromString(raw).count if raw is not None else 0
        if before >= target:
            continue
        after = changes.achieves.add(achieve_id=key, count=before + 1)
        db.set_achieve(session.player_id, key, after.SerializeToString())
    if changes.achieves and NEWCOMER in getattr(session, "active_event_ids", ()):
        session.send(MsgId.AchieveNotice, changes, 0)


def _claimed(player, system):
    return {int(key) for (key,) in db.conn.execute("SELECT key FROM claimed_rewards WHERE player_id=? AND system=?",
                                                   (player, system))}


def _mask(player):
    return sum(1 << index for index in _claimed(player, "newcomer_tier"))


def update(session, instant, row, *, force):
    counts = _counts(session.player_id, session)
    old = getattr(session, "newcomer_counts", {})
    if not force and counts is old:
        session.newcomer_checked = time.monotonic()
        return
    changed = pb.AchieveNotice(status=pb.StatusCode_OK)
    for key, value in counts.items():
        if value and (force or old.get(key) != value):
            changed.achieves.add(achieve_id=key, count=value)
    if changed.achieves:
        session.send(MsgId.AchieveNotice, changed, 0)
    session.newcomer_counts = counts
    session.newcomer_checked = time.monotonic()
    if force:
        reply = pb.ActivityQuestDataNotice(status=pb.StatusCode_OK)
        info = reply.info.add(activity_id=NEWCOMER, open_day=_age(session.player_id, instant, row),
                              progress_reward=_mask(session.player_id),
                              reward_achieve=sorted(_claimed(session.player_id, "newcomer_goal")))
        for col, attr in (("opening_time", "open_time"), ("closing_time", "close_time")):
            if row.get(col):
                stamp = datetime.fromisoformat(row[col]).replace(tzinfo=shop.CN)
                setattr(info, attr, int(stamp.timestamp() * 1000))
        session.send(MsgId.ActivityQuestDataNotice, reply, 0)


def heartbeat(session, instant):
    if NEWCOMER in getattr(session, "active_event_ids", ()) and time.monotonic() - getattr(session, "newcomer_checked", 0) >= 15:
        update(session, instant, res.index("Activity", "activity")[NEWCOMER], force=False)


def _claim_day(session, req, rsp, pending):
    # The PC button sends Days, then marks every completed condition on that day as rewarded.
    player = session.player_id
    counts = _counts(player, session)
    claimed = _claimed(player, "newcomer_goal")
    definitions = res.index("Achieve", "achieve")
    amounts = Counter()
    keys = []
    already_paid = False
    for task in tasks():
        if task["days"] != req.param:
            continue
        key = task["achieve_i_d"]
        if key in claimed:
            already_paid = True
        elif counts[key] >= definitions[key]["count_param"]:
            keys.append(key)
            for item in task["activity_quest_item"]:
                amounts[item["item_i_d"]] += item["item_num"]
    if not keys:
        return pb.StatusCode_REPEAT_GET_REWARD if already_paid else pb.StatusCode_FAIL
    catalog = res.index("Item", "item")
    if not amounts or any(template not in catalog or amount <= 0 for template, amount in amounts.items()):
        return pb.StatusCode_CFG_NOT_FOUND
    db.conn.executemany("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,'newcomer_goal',?)",
                        ((player, str(key)) for key in keys))
    try:
        pending.grant(amounts, rsp.rewards)
    except shop.UnsupportedGoods:
        return pb.StatusCode_CFG_NOT_FOUND
    return pb.StatusCode_OK


def claim(session, req, rsp):
    from private_activity_rewards import _reward
    from private_events import current, settings
    if req.activity_id != NEWCOMER:
        return pb.StatusCode_FAIL
    instant = shop.now()
    row = current(res.index("Activity", "activity")[NEWCOMER], instant, settings(instant))
    if row is None:
        return pb.StatusCode_Activity_Close
    if not req.is_progress and 1 <= req.param <= 7:
        if req.param > _age(session.player_id, instant, row):
            return pb.StatusCode_FAIL
        status = gameplay_write(session, req, rsp, _claim_day)
        rsp.param = req.param
        if status == pb.StatusCode_OK:
            rsp.reward_id = _mask(session.player_id)
            update(session, instant, row, force=True)
        return status
    if req.is_progress:
        tier = next((r for r in tiers() if r["index"] == req.param), None)
        if not tier:
            return pb.StatusCode_BAD_REQ
        token = shop.balance(session.player_id, tier["condition_item_i_d"])
        if not token or token.main_item.base_item.num < tier["condition_item_num"]:
            return pb.StatusCode_ITEM_NOT_ENOUGH
        amounts = {tier["reward_item_i_d"]: tier["reward_item_num"]}
        system = "newcomer_tier"
    else:
        task = next((r for r in tasks() if r["achieve_i_d"] == req.param), None)
        if not task:
            return pb.StatusCode_BAD_REQ
        if task["days"] > _age(session.player_id, instant, row):
            return pb.StatusCode_FAIL
        if _counts(session.player_id)[req.param] < res.index("Achieve", "achieve")[req.param]["count_param"]:
            return pb.StatusCode_FAIL
        amounts = {r["item_i_d"]: r["item_num"] for r in task["activity_quest_item"]}
        system = "newcomer_goal"
    rsp.is_progress, rsp.param = req.is_progress, req.param
    status = _reward(session, system, req.param, amounts, rsp)
    if status == pb.StatusCode_OK:
        rsp.reward_id = _mask(session.player_id)
        update(session, instant, row, force=True)
    return status
