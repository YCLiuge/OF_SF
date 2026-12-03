"""Resume pending story objectives from durable battle records."""
from proto import net_pb2 as pb
from utils import db
from utils.pb_create import make_QuestNotice, quest_event_index
from utils.res_loader import res


_field_conditions = {11000531: (1, "flag_wins"), 11000641: (1, "flag_wins"),
                     11000741: (1, "scenic_spots")}
_cache = None


def _catalog():
    global _cache
    quests = res.index("Quest", "quest")
    phases = res.index("Quest", "condition_set_group")
    rules = res.index("Achieve", "achieve")
    if _cache and _cache[0] is quests and _cache[1] is phases and _cache[2] is rules:
        return _cache[3:]
    from private_flag_battle import special_battles

    events, _ = quest_event_index(quests, phases)
    flags = special_battles()
    facts, steps = {}, set()
    for aid, matches in events.items():
        rule = rules.get(aid, {})
        if rule.get("count_param") != 1 or len(rule.get("param", ())) != 1:
            continue
        kind, target = rule["new_achieve_condition"], rule["param"][0]
        if kind == 6:
            source = None
        elif aid in _field_conditions:
            source = _field_conditions[aid]
        elif kind == 4 and target in flags:
            source = flags[target], "flag_wins"
        else:
            continue
        facts[aid] = source, target
        steps.update(key for _, key in matches)
    _cache = quests, phases, rules, facts, tuple(sorted(steps))
    return _cache[3:]


def prior_conditions(session, quest):
    from private_dungeons import load

    facts, _ = _catalog()
    if quest.status != pb.QuestStatus_InProgress:
        return ()
    row = res.index("Quest", "quest")[quest.quest_id]
    phases = res.index("Quest", "condition_set_group")[row["condition_set_group_i_d"]]
    pending = {c.condition_id for c in quest.conditions if c.status == pb.QuestStatus_InProgress}
    phase = next((pending.intersection(p["achieve_condition_i_d"]) for p in phases["quest_condition_set"]
                  if pending.intersection(p["achieve_condition_i_d"])), ())
    credited = []
    for aid in phase:
        entry = facts.get(aid)
        if not entry:
            continue
        field, target = entry
        if field is None:
            completed = load(session.player_id, target).finish_times
        else:
            scene, namespace = field
            value = db.conn.execute("SELECT CAST(v AS INTEGER) FROM player_kv WHERE player_id=? AND ns=? AND k=?",
                                    (session.player_id, f"{namespace}:{scene}", str(target))).fetchone()
            completed = value[0] if value else 0
        if completed > 0:
            credited.append(aid)
    return credited


def restore(session):
    _, keys = _catalog()
    if not keys:
        return
    placeholders = ",".join("?" for _ in keys)
    rows = db.conn.execute(f"SELECT quest_blob FROM quests WHERE player_id=? AND quest_id IN ({placeholders})",
                           (session.player_id, *keys)).fetchall()
    satisfied = set()
    for (raw,) in rows:
        satisfied.update(prior_conditions(session, pb.Quest.FromString(raw)))
    if satisfied:
        make_QuestNotice(session, satisfied)
