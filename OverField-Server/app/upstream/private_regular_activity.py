"""Native activity objectives backed by server-observed progress and per-player receipts."""
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
from hashlib import blake2s

from network.msg_id import MsgId
from proto import net_pb2 as pb
from realm_event_cycles import scope
from realm_events import DAILY, WISH
from realm_permanent_events import RECHARGE
from utils import db
from utils.res_loader import res
import private_shop as shop


# Native request pool IDs and the lists used by PlayerActivityRegular to render them.
POOLS = ((1, "daily_pool_i_d", "daily_achieve"), (2, "random_pool_i_d", "daily_achieve"),
         (3, "pool_i_d", "pool_achieve"), (4, "daily_refresh_pool_i_d", "daily_refresh_achieve"))
VERIFIED_DAILY = {22, 26, 46, 51, 61, 62, 63, 64, 74, 75, 76, 80, 86}


def setup():
    db.conn.execute("""CREATE TABLE IF NOT EXISTS regular_event_counts(
        player INTEGER NOT NULL, edition TEXT NOT NULL, period TEXT NOT NULL, kind INTEGER NOT NULL,
        param INTEGER NOT NULL, count INTEGER NOT NULL,
        PRIMARY KEY(player,edition,period,kind,param)) WITHOUT ROWID""")


def eligible(row):
    return row.get("new_activity_type") == 4 and row["i_d"] not in RECHARGE | {DAILY, WISH}


@lru_cache(maxsize=512)
def goals(template, player, day):
    config = res.index("ActivityRegular", "activity_regular").get(template, {})
    pools = res.index("ActivityRegular", "activity_regular_pool")
    rules = res.index("Achieve", "achieve")
    entries = []
    for pool, field, wire in POOLS:
        if field not in config:
            continue
        values = pools[config[field]]["activity_regular_pool_item"]
        if pool in (2, 4):
            if pool == 2:
                values = [g for g in values if rules[g["achieve_i_d"]]["new_achieve_condition"] in VERIFIED_DAILY]
            # A stable daily selection survives reconnects and process restarts.
            def rank(g):
                return blake2s(f"{player}:{template}:{day}:{g['achieve_i_d']}".encode()).digest()
            values = sorted(values, key=rank)[:3 if pool == 2 else 1]
        for goal in values:
            key = goal["achieve_i_d"]
            rule = rules[key]
            entries.append((key, pool, wire, rule, goal["activity_regular_pool_reward_item"]))
    return tuple(entries)


def day_of(instant):
    return (instant - timedelta(hours=5)).date().isoformat()


def increment(player, edition, period, kind, param, amount):
    db.conn.execute("""INSERT INTO regular_event_counts VALUES(?,?,?,?,?,?)
        ON CONFLICT(player,edition,period,kind,param) DO UPDATE SET count=count+excluded.count""",
        (player, str(edition), period, kind, param, amount))


def entries(session, row, instant):
    day = day_of(instant)
    player, edition = session.player_id, str(scope(row))
    options = goals(row.get("activity_i_d", row["i_d"]), player, day)
    if any(pool == 3 and rule["new_achieve_condition"] == 82 for _,pool,_,rule,_ in options):
        if db.conn.execute("INSERT OR IGNORE INTO regular_event_counts VALUES(?,?,?,?,?,1)",
                           (player,edition,day,82,0)).rowcount:
            increment(player, edition, "", 82, 0, 1)
    counts = {(period,k,p): n for period,k,p,n in db.conn.execute(
        "SELECT period,kind,param,count FROM regular_event_counts WHERE player=? AND edition=? AND period IN ('',?)",
        (player,edition,day))}
    receipts = {k for k, in db.conn.execute(
        "SELECT key FROM claimed_rewards WHERE player_id=? AND system='regular_event' AND key>=? AND key<?",
        (player, edition+":", edition+";"))}
    result = []
    for key,pool,wire,rule,reward in options:
        period = "" if pool == 3 else day
        params = rule.get("param", ())
        kind, target = rule["new_achieve_condition"], rule["count_param"]
        count = counts.get((period,kind,params[0] if params else 0),0)
        if kind == 82 and pool != 3:
            count = 1
        elif kind == 136 and params:
            quest = db.get_quest(player, params[0])
            count = int(bool(quest) and pb.Quest.FromString(quest).status == pb.QuestStatus_Finish)
        elif pool == 3 and kind != 82:
            raw = db.get_achieve(player, key)
            if raw:
                count = max(count,pb.Achieve.FromString(raw).count)
        receipt = f"{edition}:{period}:{key}"
        result.append((key,pool,wire,min(count,target),target,receipt,receipt in receipts,reward))
    return result


def send(session, rows, instant):
    counts = pb.AchieveNotice(status=pb.StatusCode_OK)
    notice = pb.ActivityRegularDataNotice(status=pb.StatusCode_OK)
    for row in rows:
        if not eligible(row):
            continue
        info = notice.info.add(activity_id=row["i_d"])
        for field,column in (("open_time","opening_time"),("close_time","closing_time")):
            if row.get(column):
                stamp = datetime.fromisoformat(row[column]).replace(tzinfo=shop.CN)
                setattr(info,field,int(stamp.timestamp()*1000))
        for key,_,wire,count,_,_,claimed,_ in entries(session,row,instant):
            getattr(info,wire).add(achieve_id=key,is_reward=claimed)
            counts.achieves.add(achieve_id=key,count=count)
    if counts.achieves:
        session.send(MsgId.AchieveNotice,counts,0)
    if notice.info:
        session.send(MsgId.ActivityRegularDataNotice,notice,0)


def record(session, kind, amount=1, param=None):
    rows = getattr(session,"regular_event_rows", ())
    if not rows or amount <= 0:
        return
    instant = shop.now()
    day = day_of(instant)
    delta = pb.AchieveNotice(status=pb.StatusCode_OK)
    for row in rows:
        if not shop.in_window(row,instant):
            continue
        edition = scope(row)
        matches = {}
        for key,pool,_,rule,_ in goals(row.get("activity_i_d", row["i_d"]),session.player_id,day):
            if rule["new_achieve_condition"] == kind and tuple(rule.get("param",())) == (() if param is None else (param,)):
                matches.setdefault("" if pool == 3 else day,[]).append((key,rule["count_param"]))
        for period,targets in matches.items():
            increment(session.player_id,edition,period,kind,param or 0,amount)
            total, = db.conn.execute("SELECT count FROM regular_event_counts WHERE player=? AND edition=? AND period=? AND kind=? AND param=?",
                                     (session.player_id,str(edition),period,kind,param or 0)).fetchone()
            for key,target in targets:
                if total - amount < target:
                    delta.achieves.add(achieve_id=key,count=min(total,target))
    if delta.achieves:
        session.send(MsgId.AchieveNotice,delta,0)


def claim(session, req, rsp):
    from private_activity_rewards import _reward
    from private_events import current, settings
    raw = res.index("Activity","activity").get(req.activity_id)
    if not raw or not eligible(raw):
        return pb.StatusCode_BAD_REQ
    instant = shop.now()
    row = current(raw,instant,settings(instant,session=session))
    if not row:
        return pb.StatusCode_Activity_Close
    found = next((r for r in entries(session,row,instant) if r[0] == req.param), None)
    if found is None or req.pool_type != found[1]:
        return pb.StatusCode_BAD_REQ
    _,_,_,count,target,receipt,claimed,reward = found
    if not claimed:
        if count < target:
            return pb.StatusCode_BAD_REQ
        amounts = Counter()
        for item in reward:
            amounts[item["item_i_d"]] += item["item_num"]
        status = _reward(session,"regular_event",receipt,amounts,rsp)
        if status not in (pb.StatusCode_OK,pb.StatusCode_REPEAT_GET_REWARD):
            return status
    rsp.param,rsp.pool_type = req.param,req.pool_type
    send(session,(row,),instant)
    return pb.StatusCode_OK
