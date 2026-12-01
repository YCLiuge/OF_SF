"""Resolve native achievement-book progress from durable counters and recoverable facts."""
from collections import defaultdict

from private_map_progress import percent
from proto import net_pb2 as pb
from utils import db
from utils.achievement_dates import definitions
from utils.res_loader import res


_index = None


def _scopes():
    global _index
    targets, _ = definitions()
    if _index is None or _index[0] is not targets:
        rules = res.index("Achieve", "achieve")
        kind = {key: (rules[key]["new_achieve_condition"], tuple(rules[key].get("param", ()))) for key in targets}
        by_scope = defaultdict(list)
        for key, scope in kind.items():
            by_scope[scope].append(key)
        reward_groups = res.index("AchieveQuest", "achieve_quest_group")
        grouped = {row["achieve_group_i_d"]: tuple(rule["achieve_condition_i_d"]
                   for rule in reward_groups[row["achieve_group_i_d"]].get("achieve_quest_group_info", ()))
                   for row in res.index("AchieveQuest", "achieve_quest").values()
                   if row.get("reward_i_d") and row.get("achieve_group_i_d") in reward_groups}
        _index = (targets, kind, by_scope, grouped)
    return _index


def counts(player, achievements):
    targets, kinds, by_scope, grouped = _scopes()
    keys = tuple(key for key in achievements if key in targets)
    if not keys:
        return {}
    scopes = {kinds[key] for key in keys}
    candidates = tuple(key for scope in scopes for key in by_scope[scope])
    slots = ",".join("?" for _ in candidates)
    found = defaultdict(int)
    for key, raw in db.conn.execute(f"SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=? AND achieve_id IN ({slots})",
                                    (player, *candidates)):
        scope = kinds[key]
        found[scope] = max(found[scope], min(targets[key], pb.Achieve.FromString(raw).count))
    for system, raw in db.conn.execute("SELECT system,key FROM claimed_rewards WHERE player_id=? AND system IN ('achieve_group','achieve_one')",
                                       (player,)):
        if not raw.isascii() or not raw.isdecimal():
            continue
        key = int(raw)
        proof = grouped.get(key, ()) if system == "achieve_group" else (key,)
        for goal in proof:
            scope = kinds.get(goal)
            if scope in scopes:
                found[scope] = max(found[scope], targets[goal])
    captain = (36, ())
    if captain in scopes:
        level, = db.get_players_info(player, "level")
        found[captain] = max(level, found[captain])
    for scope in scopes:
        condition, params = scope
        if condition == 113 and len(params) == 1:
            found[scope] = max(found[scope], percent(player, params[0]))
    return {key: min(found[kinds[key]], targets[key]) for key in keys}
