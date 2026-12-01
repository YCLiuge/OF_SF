"""Restore catalog-checked achievement history from a portable backup."""
from private_achievement_progress import counts as book_counts
from private_dungeons import _table, progress
from proto import net_pb2 as pb
from utils import db
from utils.achievement_dates import NAMESPACE, OBSERVED, definitions, group_dates, is_date, record_imported, remember_observed


CLAIM_SYSTEMS = ("achieve_one", "achieve_group")


def validate_character(history, roster):
    from save_import_gameplay import number, numbers, row, rows

    characters = _table("Character", "character")
    objectives = _table("Character", "character_achieve")
    rewards = _table("Character", "character_achieve_reward")
    conditions = _table("Achieve", "achieve")
    result = {}
    for entry in rows(history, 100):
        actor, badge_ids, tier_ids, counts = row(entry, 4)
        number(actor)
        if actor not in roster:
            continue
        config = characters[actor]
        track = objectives.get(config.get("character_achieve_i_d"), {}).get("achieve_info", ())
        tiers = rewards.get(config.get("achieve_reward_i_d"), {}).get("achieve_reward_info", ())
        targets = {goal["achieve_i_d"]: conditions[goal["achieve_i_d"]]["count_param"] for goal in track}
        badge_ids = {number(key) for key in rows(badge_ids, 128)} & targets.keys()
        tier_ids = {number(key) for key in rows(tier_ids, 128)} & {tier["num"] for tier in tiers if tier.get("reward_item_i_d")}
        saved_badges, saved_tiers, saved_counts = result.setdefault(actor, (set(), set(), {}))
        saved_badges.update(badge_ids)
        saved_tiers.update(tier_ids)
        for pair in rows(counts, 128):
            key, count = numbers(pair, 2)
            count = min(count, targets.get(key, 0))
            if count:
                saved_counts[key] = max(count, saved_counts.get(key, 0))
    return [[actor, sorted(badges), sorted(tiers), sorted(counts.items())]
            for actor, (badges, tiers, counts) in sorted(result.items()) if badges or tiers or counts]


def validate_book(book):
    from save_import_gameplay import number, row, rows

    if type(book) is not dict or set(book) != {"dates", "individual", "groups"}:
        raise ValueError("invalid achievement history")
    targets, _ = definitions()
    data = _table("AchieveQuest", "achieve_quest_group")
    claimable_groups = {cfg["achieve_group_i_d"] for cfg in _table("AchieveQuest", "achieve_quest").values()
                        if cfg.get("reward_i_d")} & data.keys()
    groups = {number(key) for key in rows(book["groups"], 2048)} & claimable_groups
    individual = {number(key) for key in rows(book["individual"], 2048)} & targets.keys()
    dates = {}
    for value in rows(book["dates"], 2048):
        key, stamp = row(value, 2)
        number(key)
        number(stamp, 0x7fffffffffffffff)
        if key in targets and is_date(stamp):
            dates[key] = min(stamp, dates.get(key, stamp))
    return {"dates": sorted(dates.items()), "individual": sorted(individual), "groups": sorted(groups)}


def _save_progress(player, key, count):
    if count > progress(player, key):
        achieve = pb.Achieve(achieve_id=key, count=count)
        db.set_achieve(player, key, achieve.SerializeToString(), record_finish=False)


def repair(player, plan):
    """Merge history into an existing imported role using the caller's account transaction."""
    from save_import_field import restore_history
    for key, count in plan.get("achievements", ()):
        _save_progress(player, key, count)
    if "map_history" in plan:
        restore_history(player, plan["map_history"])
    restore(player, plan)


def restore(player, plan):
    for actor, badges, tiers, counts in plan.get("character_achievements", ()):
        if badges or tiers:
            char = pb.Character.FromString(db.get_characters(player, actor)[0])
            char.rewarded_achievement_id_lst[:] = sorted(set(char.rewarded_achievement_id_lst).union(badges))
            char.reward_index_lst[:] = sorted(set(char.reward_index_lst).union(tiers))
            db.set_character(player, actor, char.SerializeToString())
        for key, count in counts:
            _save_progress(player, key, count)

    if "field_progress" in plan or "map_history" in plan:
        from private_collection_achievements import recover
        for key, count in recover(player, force=True):
            _save_progress(player, key, count)

    targets, _ = definitions()
    book = plan.get("achievement_book")
    if book:
        groups = _table("AchieveQuest", "achieve_quest_group")
        completed = set(book["individual"])
        for key, stamp in book["dates"]:
            completed.add(key)
            record_imported(db.conn, player, key, stamp)
        for key in book["groups"]:
            completed.update(goal["achieve_condition_i_d"] for goal in groups[key]["achieve_quest_group_info"])
        for key in completed & targets.keys():
            _save_progress(player, key, targets[key])
        for system, keys in zip(CLAIM_SYSTEMS, (book["individual"], book["groups"])):
            db.conn.executemany("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)",
                                ((player, system, str(key)) for key in keys))

    resolved = book_counts(player, targets)
    for key, count in resolved.items():
        _save_progress(player, key, count)
    complete = [key for key, count in resolved.items() if count >= targets[key]]
    missing = set(complete) - group_dates(db.conn, player, complete).keys()
    if missing:
        remember_observed(db.conn, player, missing, plan.get("achievements_observed_at"))


def snapshot(conn, player, result):
    for ns, key, stamp in conn.execute("SELECT ns,k,v FROM player_kv WHERE player_id=? AND ns IN (?,?)", (player, NAMESPACE, OBSERVED)):
        if str(key).isdecimal():
            result[ns, int(key)] = stamp
    for system, key, stamp in conn.execute("SELECT system,key,claim_time FROM claimed_rewards WHERE player_id=? "
                                           "AND system IN (?,?)", (player, *CLAIM_SYSTEMS)):
        if str(key).isdecimal():
            result[system, int(key)] = stamp


def undo(conn, player, kind, key, prior):
    if kind in (NAMESPACE, OBSERVED):
        if prior is None:
            conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns=? AND k=?", (player, kind, str(key)))
        else:
            conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,?,?,?)", (player, kind, str(key), prior))
    elif prior is None:
        conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND system=? AND key=?", (player, kind, str(key)))
    else:
        conn.execute("INSERT OR REPLACE INTO claimed_rewards VALUES(?,?,?,?)", (player, kind, str(key), prior))
