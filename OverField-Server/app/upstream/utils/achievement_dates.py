"""Persist achievement book completion instants in the retail protocol's Unix seconds."""
from time import time

from proto.net_pb2 import Achieve
from utils.res_loader import res


NAMESPACE = "achieve_finish"
OBSERVED = "achieve_first_observed"
_catalog = None


def definitions():
    global _catalog
    if "AchieveQuest" not in res or "Achieve" not in res:
        return {}, ()
    groups = res.index("AchieveQuest", "achieve_quest_group")
    rules = res.index("Achieve", "achieve")
    if _catalog is None or _catalog[0] is not groups or _catalog[1] is not rules:
        targets = {key: rules[key]["count_param"] for group in groups.values()
                   for row in group.get("achieve_quest_group_info", ())
                   if (key := row.get("achieve_condition_i_d")) in rules and rules[key].get("count_param")}
        captain = tuple((key, target) for key, target in targets.items()
                        if rules[key]["new_achieve_condition"] == 36 and not rules[key].get("param"))
        _catalog = (groups, rules, targets, captain)
    return _catalog[2:]


def record(conn, player, achievement, stamp):
    return conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,?,?,?)",
                        (player, NAMESPACE, str(achievement), stamp)).rowcount


def is_date(stamp):
    return type(stamp) is int and 1672531200 <= stamp <= int(time()) + 86400


def record_imported(conn, player, achievement, stamp):
    conn.execute("INSERT INTO player_kv VALUES(?,?,?,?) ON CONFLICT(player_id,ns,k) "
                 "DO UPDATE SET v=CASE WHEN CAST(v AS INTEGER)<1672531200 THEN excluded.v "
                 "ELSE min(CAST(v AS INTEGER),excluded.v) END", (player, NAMESPACE, str(achievement), stamp))


def remember_observed(conn, player, achievements, stamp=None):
    stamp = stamp if is_date(stamp) else int(time())
    conn.executemany("INSERT INTO player_kv VALUES(?,?,?,?) ON CONFLICT(player_id,ns,k) "
                     "DO UPDATE SET v=min(CAST(v AS INTEGER), excluded.v)",
                     ((player, OBSERVED, str(key), stamp) for key in achievements))
    return stamp


def record_transition(conn, player, achievement, after):
    target = definitions()[0].get(achievement)
    if not target or Achieve.FromString(after).count < target:
        return 0
    previous = conn.execute("SELECT achieve_blob FROM achieve WHERE player_id=? AND achieve_id=?",
                            (player, achievement)).fetchone()
    if previous and Achieve.FromString(previous[0]).count >= target:
        return 0
    stamp = int(time())
    return stamp if record(conn, player, achievement, stamp) else 0


def group_dates(conn, player, achievements):
    params = tuple(str(key) for key in achievements)
    if not params:
        return {}
    placeholders = ",".join("?" for _ in params)
    exact, observed = {}, {}
    for namespace, key, stamp in conn.execute(
            f"SELECT ns,k,v FROM player_kv WHERE player_id=? AND ns IN (?,?) AND k IN ({placeholders})",
            (player, NAMESPACE, OBSERVED, *params)):
        if is_date(stamp):
            (exact if namespace == NAMESPACE else observed)[int(key)] = stamp
    return observed | exact
