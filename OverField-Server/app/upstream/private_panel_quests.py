"""Accept and settle authored NPC commissions and event dialogue quests."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from private_first_quest import save, saved, within_target
from private_story_objectives import at_fount
from utils import db
from utils.pb_create import make_Quest, make_QuestNotice
from utils.res_loader import res


# Plaza Home_Day_001_Modify, each NPC's Npc触发器/监听器 projected onto its walkable floor.
# The original game uses a player collider, while its position packets give the character's feet.
_SPHERES = {
    10003: (-7.381403, 20.946506), 10004: (1.347965, -20.455846),
    10007: (-19.938742, 8.824494), 10008: (1.406232, 40.444673),
}
_npc_source = None
_delegates = {}


def delegates():
    global _npc_source, _delegates
    if _npc_source is not res["NPC"]:
        pools = res.index("NPC", "delegate_quest_pool")
        result = {}
        for actor in res.index("NPC", "info").values():
            for action in actor.get("funcs", ()):
                if action.get("new_n_p_c_function") != 13:
                    continue
                pool = pools[action["sub_meter_i_d"]]
                for row in pool["delegate_quest_pool_group_info"]:
                    result[row["quest_i_d"]] = (actor["i_d"], row)
        _npc_source, _delegates = res["NPC"], result
    return _delegates


def manual_reward(row):
    return (row.get("new_type") == pb.EQuestType_DelegateQuest and row.get("limit_num") == 1
            and row.get("reward") and not row.get("is_immed_reward") and row["i_d"] in delegates())


def monster_defeated(session, monster_id):
    from private_regular_activity import record
    record(session, 1, param=monster_id)
    active = delegates().keys() & session.quests.keys()
    if not active:
        return
    definitions = res.index("Achieve", "achieve")
    hits = []
    for key in active:
        for condition in session.quests[key].conditions:
            row = definitions.get(condition.condition_id, {})
            if row.get("new_achieve_condition") == 1 and row.get("param") == [monster_id]:
                hits.append(condition.condition_id)
    notice = make_QuestNotice(session, hits)
    if notice:
        session.send(MsgId.QuestNotice, notice, 0)


def _legacy_finished(quest):
    return (quest.status == pb.QuestStatus_Finish and quest.complete_count == 1 and quest.conditions
            and all(c.status == pb.QuestStatus_Finish for c in quest.conditions))


def _imported(player):
    return db.conn.execute("""SELECT 1 FROM private_slots s JOIN private_import_receipt r USING(slot)
        WHERE s.player_id=? AND r.player=s.player_id AND r.state='applied'""", (player,)).fetchone() is not None


def show_unpaid_commissions(player, quests):
    # Older local servers marked these objectives as finished without granting the reward.
    # A finished record in an imported save may already have been paid on its original server.
    definitions = res.index("Quest", "quest")
    pending = [q for q in quests if _legacy_finished(q) and manual_reward(definitions.get(q.quest_id, {}))]
    if not pending or _imported(player):
        return
    paid = {key for (key,) in db.conn.execute("SELECT key FROM claimed_rewards WHERE player_id=? AND system='commission'",
                                             (player,))}
    for quest in pending:
        if str(quest.quest_id) not in paid:
            quest.status = pb.QuestStatus_Completed
            quest.complete_count = 0


def _near_actor(session, actor):
    if session.scene_id != 9999 or session.dungeon[0]:
        return False
    foot = session.scene_player.team.char1.pos
    x, z = foot.x / 100, foot.z / 100
    if actor == 10005:
        return at_fount(session)
    if actor in (10001, 10002):
        return within_target(100012 if actor == 10001 else 100011, x, z)
    if actor in _SPHERES:
        cx, cz = _SPHERES[actor]
        return (x - cx) ** 2 + (z - cz) ** 2 <= 1.700001 ** 2
    return False


def _state(pid, qid):
    record = saved(pid, qid)
    return record.status if record else pb.QuestStatus_Locked


def _can_take(session, actor, rule):
    if not _near_actor(session, actor):
        return False
    pid = session.player_id
    level, = db.get_players_info(pid, "level")
    # OnDelegateQuest uses map/quest_unlock_show to include a locked preview when the
    # level or prior quest fails. Once both pass, the row is in its actual state group.
    return (level >= rule.get("limit_level", 0) and
            all(_state(pid, qid) == pb.QuestStatus_Finish for qid in rule.get("before_i_d", ())))


def activity_dialogue(row):
    # These two authored editions share the same original 幽冥庭院 dialogue and objective.
    return (row["i_d"] in (5075, 260815130) and row.get("new_activity_type") == 4
            and row.get("quest_i_d") == 910101 and row.get("dialog_i_d") == 1011)


def accept(session, req, rsp):
    from private_events import current, settings
    import private_shop as shop

    quest_id = req.quest_id
    definition = res.index("Quest", "quest").get(quest_id)
    if req.quest_type != pb.EQuestType_None or not definition:
        return pb.StatusCode_BAD_REQ
    role = delegates().get(quest_id)
    if role and definition.get("new_type") == pb.EQuestType_DelegateQuest:
        if not _can_take(session, *role):
            return pb.StatusCode_BAD_REQ
    elif quest_id == 910101:
        instant, overrides = shop.now(), settings()
        if not any(activity_dialogue(row) and current(row, instant, overrides)
                   for row in res.index("Activity", "activity").values()):
            return pb.StatusCode_Activity_Close
    else:
        return pb.StatusCode_BAD_REQ

    existing = saved(session.player_id, quest_id)
    if existing and existing.status != pb.QuestStatus_Locked:
        if existing.status != pb.QuestStatus_InProgress:
            return pb.StatusCode_BAD_REQ
        rsp.quest.CopyFrom(existing)
        return pb.StatusCode_OK
    quest = make_Quest(session.player_id, quest_id)
    if not quest or not quest.conditions:
        return pb.StatusCode_CFG_NOT_FOUND
    save(session, quest)
    rsp.quest.CopyFrom(quest)
    return pb.StatusCode_OK


def claim(session, req, rsp):
    from private_activity_rewards import deliver_once
    from private_dungeons import reward_items

    quest_id = req.quest_id
    definition = res.index("Quest", "quest").get(quest_id, {})
    if req.quest_type not in (pb.EQuestType_None, pb.EQuestType_DelegateQuest) or not manual_reward(definition):
        return pb.StatusCode_BAD_REQ
    player = session.player_id
    current = saved(player, quest_id)
    if current is None:
        return pb.StatusCode_Quest_Not_Finish
    if current.status == pb.QuestStatus_Finish:
        if not _legacy_finished(current) or _imported(player):
            return pb.StatusCode_REPEAT_GET_REWARD
    elif current.status != pb.QuestStatus_Completed:
        return pb.StatusCode_Quest_Not_Finish
    actor, _ = delegates()[quest_id]
    if not _near_actor(session, actor):
        return pb.StatusCode_BAD_REQ
    status = deliver_once(session, "commission", quest_id, reward_items(player, definition["reward"]), rsp.items)
    if status == pb.StatusCode_OK:
        current.status = pb.QuestStatus_Finish
        current.complete_count = 1
        save(session, current)
        rsp.quest.CopyFrom(current)
    return status
