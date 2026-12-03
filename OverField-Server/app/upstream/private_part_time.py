"""Five national PC part-time cards, earned progress and per-role weekly bonuses."""
from collections import Counter
from datetime import date, timedelta

from network.msg_id import MsgId
from private_dungeons import reward_items
from private_events import _day
from private_first_quest import saved
from private_gameplay_transaction import run
from private_request import set_after_commit
import private_shop as shop
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_Quest
from utils.res_loader import res


# These authored cards have server-confirmed producers: stamina, gathering,
# mining, monster defeats and successful handicrafts.
TASKS = {80: 500103, 61: 500108, 63: 500110, 86: 500101, 46: 500114}
TASK_IDS = tuple(TASKS.values())


def tiers():
    config = res.index("GlobalConfig", "config", "key")
    return tuple(tuple(map(int, config[f"DayFiveQuestBonus{i}"]["values"])) for i in range(1, 4))


def active_day(player):
    row = db.conn.execute(
        "SELECT v FROM player_kv WHERE player_id=? AND ns='part_time' AND k='day'", (player,)
    ).fetchone()
    return row[0] if row else ""


def week_key(day):
    value = date.fromisoformat(day)
    return (value - timedelta(days=value.weekday())).isoformat()


def weekly_left(player, day, bonuses):
    used = dict(db.conn.execute(
        "SELECT k,CAST(v AS INTEGER) FROM player_kv WHERE player_id=? AND ns='part_time_week'",
        (player,),
    ))
    week = week_key(day)
    return tuple(max(0, limit - used.get(f"{week}:{multiplier}", 0)) for multiplier, limit, _ in bonuses)


def fill_bonus(message, counts):
    message.bonus1_left, message.bonus2_left, message.bonus3_left = counts


def daily_left(quests, bonuses):
    unclaimed = Counter(q.bonus_times for q in quests if q.status != pb.QuestStatus_Finish)
    return tuple(unclaimed[multiplier] for multiplier, _, _ in bonuses)


def publish(session, changed, quests, bonuses):
    notice = pb.QuestNotice(status=pb.StatusCode_OK, quests=changed)
    fill_bonus(notice.daily_quest_day_bonus_info, daily_left(quests, bonuses))
    session.send(MsgId.QuestNotice, notice, 0)


def ensure(session, instant, *, notify=False):
    player = session.player_id
    previous = active_day(player)
    day = max(previous, _day(instant))
    bonuses = tiers()
    remaining = weekly_left(player, day, bonuses)
    reset = day != previous
    if reset:
        multipliers = [multiplier for (multiplier, _, day_cap), left in zip(bonuses, remaining)
                       for _ in range(min(left, day_cap))]
    quests = []
    created = []
    for index, qid in enumerate(TASK_IDS):
        quest = None if reset else saved(player, qid)
        if quest is None:
            quest = make_Quest(player, qid)
            if reset and index < len(multipliers):
                quest.bonus_times = multipliers[index]
            store(player, quest)
            created.append(quest)
            session.quests.pop(qid, None)
        quests.append(quest)
    if reset:
        db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'part_time','day',?)", (player, day))
        db.conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns='part_time_week' AND k NOT LIKE ?",
                        (player, week_key(day) + ":%"))
    if notify and created:
        publish(session, created, quests, bonuses)
    return day, quests, bonuses, remaining


def store(player, quest):
    db.set_quest(player, quest.quest_id, quest.SerializeToString())


def snapshot(session, detail):
    _, quests, bonuses, remaining = ensure(session, shop.now())
    detail.quests.extend(quests)
    fill_bonus(detail.daily_quest_bonus_day_left, daily_left(quests, bonuses))
    fill_bonus(detail.daily_quest_bonus_week_left, remaining)


def tick(session):
    instant = shop.now()
    if instant.timestamp() < getattr(session, "part_time_next_check", 0):
        return
    ensure(session, instant, notify=True)
    tomorrow = (instant - timedelta(hours=5) + timedelta(days=1)).replace(hour=5, minute=0, second=0, microsecond=0)
    set_after_commit(session, "part_time_next_check", tomorrow.timestamp())


def record(session, kind, amount=1):
    if kind not in TASKS or amount <= 0 or not getattr(session, "logged_in", False):
        return
    instant = shop.now()
    player = session.player_id
    quest = saved(player, TASKS[kind])
    if quest is None or active_day(player) < _day(instant):
        _, quests, _, _ = ensure(session, instant, notify=True)
        quest = next(q for q in quests if q.quest_id == TASKS[kind])
    if quest.status != pb.QuestStatus_InProgress:
        return
    condition = quest.conditions[0]
    target = res.index("Achieve", "achieve")[condition.condition_id]["count_param"]
    condition.progress = min(target, condition.progress + amount)
    if condition.progress == target:
        condition.status = quest.status = pb.QuestStatus_Completed
    store(player, quest)
    session.send(MsgId.QuestNotice, pb.QuestNotice(status=pb.StatusCode_OK, quests=[quest]), 0)


def claim(session, req, rsp):
    if req.quest_id not in TASK_IDS:
        return pb.StatusCode_BAD_REQ
    day, quests, bonuses, remaining = ensure(session, shop.now(), notify=True)
    quest = next(q for q in quests if q.quest_id == req.quest_id)

    def complete(session, _req, rsp, change):
        if quest.status == pb.QuestStatus_Finish:
            return pb.StatusCode_REPEAT_GET_REWARD
        if quest.status != pb.QuestStatus_Completed:
            return pb.StatusCode_Quest_Not_Finish
        player = session.player_id
        definition = res.index("Quest", "quest")[quest.quest_id]
        goods = reward_items(player, definition["reward"])
        if not goods:
            return pb.StatusCode_CFG_NOT_FOUND
        multiplier = quest.bonus_times
        if multiplier > 1:
            tier = next((left for (times, _, _), left in zip(bonuses, remaining) if times == multiplier), 0)
            if not tier:
                return pb.StatusCode_BAD_REQ
            db.conn.execute("""INSERT INTO player_kv VALUES(?,'part_time_week',?,1)
                ON CONFLICT(player_id,ns,k) DO UPDATE SET v=CAST(v AS INTEGER)+1""",
                (player, f"{week_key(day)}:{multiplier}"))
        change.grant({item: count * multiplier for item, count in goods.items()}, rsp.items)
        quest.conditions[0].status = quest.status = pb.QuestStatus_Finish
        quest.complete_count = 1
        store(player, quest)
        rsp.quest.CopyFrom(quest)
        notice = pb.QuestNotice(status=pb.StatusCode_OK, quests=[quest])
        fill_bonus(notice.daily_quest_day_bonus_info, daily_left(quests, bonuses))
        change.notices.append((MsgId.QuestNotice, notice))
        return pb.StatusCode_OK

    return run(session, req, rsp, complete)
