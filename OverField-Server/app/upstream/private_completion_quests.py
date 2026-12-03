"""Finish the permanent quest journal in a player's opt-in redemption transaction."""
from network.msg_id import MsgId
from private_extra_story_rewards import terminals
from private_panel_quests import manual_reward
from private_story_catalog import catalog, chapter_state
from proto import net_pb2 as pb
from save_import_quests import activity_quests, classify
from utils import db
from utils.pb_create import make_Quest
from utils.res_loader import res


def complete_quests(session, pending):
    player = session.player_id
    main_steps = {step for _, _, steps in catalog().values() for step in steps}
    event_ids = activity_quests()
    targets = res.index("Achieve", "achieve")
    existing = dict(db.conn.execute("SELECT quest_id,quest_blob FROM quests WHERE player_id=?", (player,)))
    updates, receipts, finished = [], [], set()
    notice = pb.QuestNotice(status=pb.StatusCode_OK)
    for key, row in res.index("Quest", "quest").items():
        if key not in main_steps and classify(row, event_ids) != "persistent":
            continue
        quest = make_Quest(player, key)
        if quest is None:
            raise ValueError(f"Missing permanent quest configuration for {key}")
        raw = existing.get(key)
        previous = pb.Quest.FromString(raw) if raw else quest
        progress = {c.condition_id: c.progress for c in previous.conditions}
        quest.status = pb.QuestStatus_Finish
        quest.complete_count = max(previous.complete_count, 1)
        quest.bonus_times = max(previous.bonus_times, 1)
        for cond in quest.conditions:
            cond.status = pb.QuestStatus_Finish
            cond.progress = max(progress.get(cond.condition_id, 0), targets[cond.condition_id].get("count_param", 0))
        data = quest.SerializeToString()
        if data != raw:
            updates.append((player, key, data))
            # The client receives chapter receipts only with the login snapshot.
            if key not in main_steps:
                notice.quests.add().CopyFrom(quest)
        finished.add(key)
        if manual_reward(row):
            receipts.append((player, "commission", str(key)))
        elif key in terminals():
            receipts.append((player, "extra_story", str(key)))

    db.conn.executemany("INSERT OR REPLACE INTO quests(player_id,quest_id,quest_blob) VALUES(?,?,?)", updates)
    db.conn.executemany("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,?,?)", receipts)
    skipped_stories = set()
    for key, row in res.index("Story", "story_chapter").items():
        chapter = chapter_state(player, key)
        rewarded = set(chapter.rewarded_story_ids)
        missing = [story for story in row["story_list"] if story not in rewarded]
        if missing:
            chapter.rewarded_story_ids.extend(missing)
            db.set_chapter(player, key, chapter.SerializeToString())
            skipped_stories.update(missing)
    # Older UI panels can still submit a reward request until they reload. This
    # is session-local and visible only after the redemption commits.
    pending.after_commit.append((setattr, (session, "full_save_skipped_stories", frozenset(skipped_stories))))
    if notice.quests:
        pending.notices.append((MsgId.QuestNotice, notice))
    for key in session.quests.keys() & finished:
        pending.after_commit.append((session.quests.pop, (key, None)))
