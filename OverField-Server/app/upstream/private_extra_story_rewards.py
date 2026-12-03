"""Manual extra-story rewards from the PC quest directory, keyed by the actual terminal quest."""
from collections import defaultdict
import time

from private_dungeons import grant, reward_items
from private_first_quest import save, saved
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_Quest
from utils.res_loader import res


_sources = ()
_catalog = ({}, {})


def catalog():
    global _sources, _catalog
    sources = (res["Story"], res["Quest"])
    if _sources and all(a is b for a, b in zip(_sources, sources)):
        return _catalog
    groups = defaultdict(list)
    for row in sources[1]["quest"]["datas"]:
        if row.get("new_type") == pb.EQuestType_ExtraQuest:
            groups[row["quest_group"]].append(row)
    starts, ends = {}, {}
    for chapter in sources[0]["extra_chapter"]["datas"]:
        for entry in chapter["extra_quest"]:
            head = entry["quest_i_d"]
            rows = groups[head]
            if not rows or rows[0]["i_d"] != head:
                raise ValueError("Invalid extra-story quest chain")
            steps = tuple(step["i_d"] for step in rows)
            starts[head] = entry, steps
            tail = rows[-1]
            if tail.get("reward") and not tail.get("is_immed_reward") and tail.get("limit_num") == 1:
                ends[tail["i_d"]] = steps, tail["reward"]
    _sources, _catalog = sources, (starts, ends)
    return _catalog


def terminals():
    return catalog()[1]


def accept(session, req, rsp):
    from private_story_catalog import meets_limits
    from private_shop import now

    entry = catalog()[0].get(req.quest_id)
    if entry is None or req.quest_type not in (pb.EQuestType_ExtraQuest, pb.EQuestType_None):
        return pb.StatusCode_BAD_REQ
    config, steps = entry
    player = session.player_id
    for key in reversed(steps):
        quest = saved(player, key)
        if quest is not None and quest.status != pb.QuestStatus_Locked:
            rsp.quest.CopyFrom(quest)
            return pb.StatusCode_OK
    previous = config.get("quest_unlock")
    if previous:
        quest = saved(player, previous)
        if quest is None or quest.status not in (pb.QuestStatus_Completed, pb.QuestStatus_Finish):
            return pb.StatusCode_BAD_REQ
    level, = db.get_players_info(player, "level")
    if not meets_limits(player, config, level, now()):
        return pb.StatusCode_BAD_REQ
    quest = make_Quest(player, steps[0])
    if quest is None or not quest.conditions:
        return pb.StatusCode_CFG_NOT_FOUND
    save(session, quest)
    rsp.quest.CopyFrom(quest)
    return pb.StatusCode_OK


def manual_end(row):
    return row.get("new_type") == pb.EQuestType_ExtraQuest and row["i_d"] in terminals()


def claim(session, req, rsp):
    entry = terminals().get(req.quest_id)
    if entry is None or req.quest_type != pb.EQuestType_ExtraQuest:
        return pb.StatusCode_BAD_REQ
    player = session.player_id
    current = saved(player, req.quest_id)
    if current is None:
        return pb.StatusCode_Quest_Not_Finish
    rsp.quest.CopyFrom(current)
    paid = db.conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system='extra_story' AND key=?",
                           (player, str(req.quest_id))).fetchone()
    if paid or current.status == pb.QuestStatus_Finish or current.complete_count:
        return pb.StatusCode_REPEAT_GET_REWARD
    # ChaimReward enables the button precisely when the saved last step is Completed (2).
    if current.status != pb.QuestStatus_Completed:
        return pb.StatusCode_Quest_Not_Finish
    amounts = reward_items(player, entry[1])
    if not amounts:
        return pb.StatusCode_CFG_NOT_FOUND
    db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key,claim_time) VALUES(?,'extra_story',?,?)",
                    (player, str(req.quest_id), int(time.time())))
    grant(session, amounts, rsp.items)
    current.status = pb.QuestStatus_Finish
    current.complete_count = 1
    save(session, current)
    rsp.quest.CopyFrom(current)
    return pb.StatusCode_OK
