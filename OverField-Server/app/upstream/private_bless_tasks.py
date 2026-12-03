"""CN daily prayer objectives, native quest rows, manual rewards and next-day mail."""
from collections import Counter
from datetime import timedelta
import json
import random

from network.msg_id import MsgId
from private_dungeons import _table,reward_items
from private_events import _day
from private_gameplay_transaction import run
from private_shop import now
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_Quest

# First authored step of chapter 1 (the prologue has chapter id 10000).
UNLOCK=101011
# These goals depend on separate field-event, part-time, tide or interaction services.
# Never assign a goal that this build cannot verify on the server.
UNWIRED={522007,523011,523012,523013,523014,523015,523018}
_catalog=None


def catalog():
    global _catalog
    definition=_table("Quest","quest")
    if _catalog and _catalog[0] is definition:return _catalog[1]
    groups=_table("Quest","condition_set_group")
    goals=_table("Achieve","achieve")
    found={}
    for qid,row in definition.items():
        if row.get("new_type")!=pb.EQuestType_RandomEventQuest or row.get("reward")!=2000600:continue
        phases=groups[row["condition_set_group_i_d"]]["quest_condition_set"]
        ids=[cid for phase in phases for cid in phase["achieve_condition_i_d"]]
        if len(ids)!=1:continue
        cid=ids[0];rule=goals[cid]
        found[qid]=(cid,rule["new_achieve_condition"],tuple(rule.get("param",())),rule["count_param"])
    _catalog=(definition,found)
    return found


def selected(player):
    row=db.conn.execute("SELECT k,v FROM player_kv WHERE player_id=? AND ns='prayer_daily' LIMIT 1",(player,)).fetchone()
    if row is None:
        return "", []
    try:
        values = json.loads(row[1])
    except (TypeError, ValueError):
        return row[0], []
    definitions = catalog()
    ids = dict.fromkeys(qid for qid in values if type(qid) is int and qid in definitions) if isinstance(values, list) else {}
    return row[0], list(ids)[:4]


def unlocked(player):
    raw=db.get_quest(player,UNLOCK)
    if raw and pb.Quest.FromString(raw).status in (pb.QuestStatus_Completed,pb.QuestStatus_Finish):return True
    raw=db.get_chapter(player,10001)
    return bool(raw and 1000101 in pb.Chapter.FromString(raw).rewarded_story_ids)


def choose(player,day):
    return random.Random(f"OF_SF/prayer/{player}/{day}").sample(sorted(catalog().keys()-UNWIRED),4)


def settle_mail(session,ids,instant,publish):
    from private_wishes import send_mail
    sums=Counter()
    for qid in ids:
        raw=db.get_quest(session.player_id,qid)
        if raw and pb.Quest.FromString(raw).status==pb.QuestStatus_Completed:
            sums.update(reward_items(session.player_id,_table("Quest","quest")[qid]["reward"]))
    if sums:
        send_mail(session.player_id,"祈愿任务奖励","你似乎忘记领取昨天的祈愿奖励，其他探索队的好心人给你寄了过来。",
                  sums.items(),instant,session if publish else None,sender="系统",model_id=20)


def set_reward_phase(quest,status):
    # The PC quest list and its claim button derive readiness from the conditions themselves.
    quest.status=status
    for condition in quest.conditions:
        condition.status=status


def repair_current(session, ids):
    definitions=catalog()
    from private_first_quest import save
    for qid in ids:
        raw = db.get_quest(session.player_id, qid)
        quest = pb.Quest.FromString(raw) if raw else make_Quest(session.player_id, qid)
        cid, _, _, target = definitions[qid]
        stored = next((c for c in quest.conditions if c.condition_id == cid), None)
        complete = quest.status in (pb.QuestStatus_Completed, pb.QuestStatus_Finish)
        claimed = quest.status == pb.QuestStatus_Finish or bool(quest.complete_count)
        progress = target if complete or claimed else min(target, stored.progress if stored else 0)
        if len(quest.conditions) != 1 or stored is None:
            del quest.conditions[:]
            stored = quest.conditions.add(condition_id=cid)
        stored.progress = progress
        phase = (pb.QuestStatus_Finish if claimed else pb.QuestStatus_Completed if progress >= target
                 else pb.QuestStatus_InProgress)
        set_reward_phase(quest, phase)
        if quest.SerializeToString() != raw:
            save(session, quest)


def ensure(session,*,publish=False,instant=None,repair_on_login=False):
    instant=instant or now();day=_day(instant)
    pid=session.player_id
    before,old=selected(pid)
    if before==day:
        if not repair_on_login:
            return old
        if not unlocked(pid):
            return []
        keep = old + [qid for qid in choose(pid, day) if qid not in old][:4-len(old)]
        if keep != old:
            db.conn.execute("UPDATE player_kv SET v=? WHERE player_id=? AND ns='prayer_daily' AND k=?",
                            (json.dumps(keep), pid, day))
        repair_current(session, keep)
        return keep
    if not unlocked(pid):return []
    if old:settle_mail(session,old,instant,publish)
    all_ids=tuple(catalog())
    marks=",".join("?" for _ in all_ids)
    db.conn.execute(f"DELETE FROM quests WHERE player_id=? AND quest_id IN ({marks})",(pid,*all_ids))
    for qid in all_ids:session.quests.pop(qid,None)
    ids=choose(pid,day)
    notice=pb.QuestNotice(status=pb.StatusCode_OK)
    from private_first_quest import save
    for qid in ids:
        quest=make_Quest(pid,qid)
        save(session,quest);notice.quests.add().CopyFrom(quest)
    db.conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns='prayer_daily'",(pid,))
    db.conn.execute("INSERT INTO player_kv VALUES(?,'prayer_daily',?,?)",(pid,day,json.dumps(ids)))
    if publish:
        from private_arcade_wallet import snapshot
        summary=pb.PlayerDailyTask()
        snapshot(session,summary)
        announcement=pb.DailyTaskUpdateNotice(status=pb.StatusCode_OK,today_converted=summary.today_converted,
                                             exchange_times_left=summary.exchange_times_left)
        announcement.tasks.update(dict(enumerate(ids,1)))
        session.send(MsgId.QuestNotice,notice,0)
        session.send(MsgId.DailyTaskUpdateNotice,announcement,0)
    return ids


def fill_tasks(session,out):
    out.tasks.clear()
    out.tasks.update(dict(enumerate(ensure(session),1)))


def resync(session, ids):
    from private_arcade_wallet import snapshot
    tasks = pb.QuestNotice(status=pb.StatusCode_OK)
    for qid in ids:
        raw = db.get_quest(session.player_id,qid)
        if raw:
            tasks.quests.add().ParseFromString(raw)
    if tasks.quests:
        session.send(MsgId.QuestNotice, tasks, 0)
    summary = pb.PlayerDailyTask()
    snapshot(session, summary)
    update = pb.DailyTaskUpdateNotice(status=pb.StatusCode_OK, today_converted=summary.today_converted,
                                     exchange_times_left=summary.exchange_times_left)
    update.tasks.update(dict(enumerate((quest.quest_id for quest in tasks.quests), 1)))
    session.send(MsgId.DailyTaskUpdateNotice, update, 0)


def tick(session):
    instant=now()
    if instant.timestamp()<getattr(session,"prayer_next_check",0):return
    day, _ = selected(session.player_id)
    ids = ensure(session,publish=True,instant=instant)
    if not getattr(session, "prayer_next_check", 0) and day == _day(instant):
        resync(session, ids)
    tomorrow=(instant-timedelta(hours=5)+timedelta(days=1)).replace(hour=5,minute=0,second=0,microsecond=0)
    from private_request import set_after_commit
    set_after_commit(session,"prayer_next_check",tomorrow.timestamp())


def record(session,kind,*,amount=1,param=None,only=None):
    if amount<=0 or not getattr(session,"logged_in",False):return
    from private_regular_activity import record as activity_record
    activity_record(session,kind,amount,param)
    # Rotation also handles a native action whose packet arrives before the first ping after 05:00.
    ids=ensure(session,publish=True)
    from private_first_quest import saved,save
    changed=pb.QuestNotice(status=pb.StatusCode_OK)
    for qid in ids:
        cid,event,params,target=catalog()[qid]
        if event!=kind or only is not None and qid!=only or params!=(() if param is None else (param,)):continue
        quest=saved(session.player_id,qid)
        if not quest or quest.status!=pb.QuestStatus_InProgress:continue
        cond=quest.conditions[0];cond.progress=min(target,cond.progress+amount)
        if cond.progress>=target:
            set_reward_phase(quest,pb.QuestStatus_Completed)
        save(session,quest);changed.quests.add().CopyFrom(quest)
    if changed.quests:session.send(MsgId.QuestNotice,changed,0)


def wallet_write(pid,item,raw):
    from server.scene_data import online_session
    session=online_session(pid)
    if not session or not getattr(session,"logged_in",False):return
    # Measure the write against stored stock. Settling recovery here would
    # write behind the caller's prepared amount and overcount consumption.
    previous=db.get_item_detail(pid,item,settle_recovery=False)
    before=pb.ItemDetail.FromString(previous).main_item.base_item.num if previous else 0
    after=pb.ItemDetail.FromString(raw).main_item.base_item.num
    if item in (6019,6030,6053) and after>before:
        from private_regular_activity import record as activity_record
        activity_record(session,2,after-before,item)
    if item == 10 and before > after:
        from private_part_time import record as part_time
        part_time(session, 80, before - after)
    if item == 101 and before > after:
        from private_battle_pass import record_goal
        record_goal(session, 85, before - after)
    if item in (10,11,101) and before>after:record(session,{10:80,11:81,101:85}[item],amount=before-after)
    elif item in (101,124) and after>before:record(session,2,param=item,amount=after-before)


def claim(session,req,rsp):
    if req.quest_type!=pb.EQuestType_RandomEventQuest or req.quest_id not in catalog():return pb.StatusCode_BAD_REQ
    if req.quest_id not in ensure(session,publish=True):return pb.StatusCode_Quest_Not_Finish
    return run(session,req,rsp,claim_one)


def claim_one(session,req,rsp,change):
    from private_first_quest import saved,save
    current=saved(session.player_id,req.quest_id)
    if current is None:return pb.StatusCode_Quest_Not_Finish
    if current.status==pb.QuestStatus_Finish:return pb.StatusCode_REPEAT_GET_REWARD
    if current.status!=pb.QuestStatus_Completed:return pb.StatusCode_Quest_Not_Finish
    goods=reward_items(session.player_id,_table("Quest","quest")[req.quest_id]["reward"])
    if not goods:return pb.StatusCode_CFG_NOT_FOUND
    from private_regular_activity import record as activity_record
    activity_record(session,84)
    change.grant(goods,rsp.items)
    set_reward_phase(current,pb.QuestStatus_Finish)
    current.complete_count=1
    save(session,current)
    rsp.quest.CopyFrom(current)
    notice=pb.QuestNotice(status=pb.StatusCode_OK)
    notice.quests.add().CopyFrom(current)
    change.notices.append((MsgId.QuestNotice,notice))
    return pb.StatusCode_OK
