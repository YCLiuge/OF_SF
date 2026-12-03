"""Persistent unlocked difficulty tiers for the native world-level menu."""
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


def tiers():
    # The client looks up a row by ID, then sends its zero-based level field.
    return {row.get("level", 0): row for row in res["Level"]["world_level"]["datas"]}


def map_chest_equipment_cap(captain, tier, world_cap):
    # The native world-level description has its own map chest level cap.
    if tier == 3:
        return 69 if captain < 39 else 79
    if tier == 4:
        return 79 if captain < 42 else 89
    return world_cap


def normalize_saved_levels(conn):
    maximum = max(tiers())
    conn.execute("""UPDATE players SET world_level=min(?,max(0,cast(coalesce(world_level,0) AS INTEGER)))
                    WHERE typeof(world_level)!='integer' OR world_level NOT BETWEEN 0 AND ?""", (maximum, maximum))
    conn.execute("""UPDATE player_kv SET v=min(?,max(0,cast(coalesce(v,0) AS INTEGER)))
                    WHERE ns='world_level' AND k='highest' AND (typeof(v)!='integer' OR v NOT BETWEEN 0 AND ?)""",
                 (maximum, maximum))


def state(player):
    captain, current = db.get_players_info(player, "level,world_level")
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='world_level' AND k='highest'",
                          (player,)).fetchone()
    # Earlier saves stored the selected tier only. Preserve it before lowering difficulty.
    return captain, current, max(current, int(row[0]) if row else 0)


def select_level(conn, player, selected, *, unlocked=None):
    # A legacy role may only have its previously selected level as evidence of its highest unlock.
    maximum = max(tiers())
    conn.execute("""INSERT INTO player_kv(player_id,ns,k,v)
                    SELECT player_id,'world_level','highest',min(?,max(coalesce(world_level,0),?))
                    FROM players WHERE player_id=?
                    ON CONFLICT(player_id,ns,k) DO UPDATE SET v=min(?,max(cast(coalesce(player_kv.v,0) AS INTEGER),excluded.v))""",
                 (maximum, max(selected, unlocked or 0), player, maximum))
    conn.execute("UPDATE players SET world_level=? WHERE player_id=?", (selected, player))


def objectives(player, captain, config):
    for row in config.get("world_level_info", ()):
        aid = row.get("achieve_i_d")
        if not aid:
            continue
        rule = res.index("Achieve", "achieve")[aid]
        raw = db.get_achieve(player, aid)
        count = pb.Achieve.FromString(raw).count if raw else 0
        if rule["new_achieve_condition"] == 36:
            count = max(count, captain)
        elif rule["new_achieve_condition"] == 6 and len(rule.get("param", ())) == 1:
            dungeon = db.get_dungeon(player, rule["param"][0])
            if dungeon:
                count = max(count, pb.DungeonData.FromString(dungeon).finish_times)
        goal = rule["count_param"]
        yield aid, min(count, goal), goal


def list_levels(session, req, rsp):
    captain, _, highest = state(session.player_id)
    for tier, row in sorted(tiers().items()):
        if tier <= highest:
            rsp.unlock_world_levels.append(tier)
        for aid, count, _ in objectives(session.player_id, captain, row):
            rsp.achieves.add(achieve_id=aid, count=count)
    return pb.StatusCode_OK


def unlock(session, req, rsp):
    player, tier = session.player_id, req.world_level
    captain, current, highest = state(player)
    rsp.world_level = current
    config = tiers().get(tier)
    if not config:
        return pb.StatusCode_BAD_REQ
    if tier <= highest:
        return pb.StatusCode_OK
    if tier != highest + 1:
        return pb.StatusCode_WORLD_LEVEL_LOCKED
    if any(count < goal for _, count, goal in objectives(player, captain, config)):
        return pb.StatusCode_WORLD_LEVEL_ACHIEVE_NOT_FINISH
    select_level(db.conn, player, tier)
    rsp.world_level = tier
    return pb.StatusCode_OK


def change(session, req, rsp):
    player, tier = session.player_id, req.world_level
    _, current, highest = state(player)
    rsp.world_level = current
    if tier not in tiers():
        return pb.StatusCode_BAD_REQ
    if tier > highest:
        return pb.StatusCode_WORLD_LEVEL_LOCKED
    if tier == current:
        return pb.StatusCode_WORLD_LEVEL_NOW_IN
    select_level(db.conn, player, tier)
    rsp.world_level = tier
    return pb.StatusCode_OK
