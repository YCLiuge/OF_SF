"""Player-scoped in-game preferences with committed reads and transactional updates."""
import sqlite3

from utils import db

MAX_KEYS = 1024
MAX_KEY_BYTES = 256
MAX_VALUE_BYTES = 32768
# Guide.bytes, November 7 PC release, AllGuideDatas.guide.datas[*].i_d.
NATIVE_GUIDES = ("1001", "1002", "1003")
BEGINNER_GUIDE = "BeginnerGuideKey"

# The retail UIGuideSystem stores these overlays independently of BeginnerGuideKey.
# Its once-only callback interprets any nonempty value as seen and writes "已显示".
GUIDE_SHOWN = "已显示"
PHOTO_GUIDES = frozenset("引导图片_引导界面-拍照引导" + step for step in "一二三")
TREE_GUIDES = {
    "引导图片_引导界面-点击徽章按钮": 100032,
    "引导图片_引导界面-点击二段跳按钮": 100032,
    "引导图片_引导界面-点击二段跳激活": 100032,
    "引导图片_引导界面-点击二段跳跃按钮": 100035,
    "引导图片_引导界面-点击徽章按钮_能力": None,
    "引导图片_引导界面-点击徽章能力按钮": None,
}
FUNCTION_GUIDES = PHOTO_GUIDES | TREE_GUIDES.keys()


def guide_ids(value):
    return dict.fromkeys(str(int(x)) for x in value.split(",")
                         if len(x) <= 10 and x.isascii() and x.isdecimal() and 0 < int(x) <= 2147483647)


def _completed_guides(player, key, reader=None):
    if key not in (BEGINNER_GUIDE, "BlessingTreeTutotal") and key not in FUNCTION_GUIDES:
        return False
    conn = reader if reader is not None else db.conn
    return bool(conn.execute("SELECT 1 FROM player_kv WHERE player_id=? AND ns='profile' AND k='guides_completed'",
                             (player,)).fetchone())


def _functional_guide_seen(player, key, reader):
    conn = reader if reader is not None else db.conn
    if key in PHOTO_GUIDES:
        # A successful camera post is evidence for old roles without an archive flag.
        return bool(conn.execute("SELECT 1 FROM realm_photo_quotas WHERE player=? AND used>0",
                                 (player,)).fetchone())
    quest_id = TREE_GUIDES[key]
    if quest_id is None:
        return False
    from proto import net_pb2 as pb
    row = conn.execute("SELECT quest_blob FROM quests WHERE player_id=? AND quest_id=?",
                       (player, quest_id)).fetchone()
    if not row:
        return False
    quest = pb.Quest.FromString(row[0])
    return quest.status in (pb.QuestStatus_Completed, pb.QuestStatus_Finish)


def _finished_value(*values):
    done = {}
    for value in values:
        finished, _, pending = (value or "").partition(";")
        done.update(guide_ids(finished))
        done.update(guide_ids(pending))
    done.update(dict.fromkeys(NATIVE_GUIDES))
    return ",".join(done) + ";"


def _merge_guide_progress(previous, value):
    """Keep finished lessons if a reconnect submits a stale or empty queue."""
    if not previous and not value:
        return ""
    finished, _, pending = value.partition(";")
    done = guide_ids(previous.partition(";")[0]) | guide_ids(finished)
    queued = (key for key in guide_ids(pending) if key not in done)
    return ",".join(done) + ";" + ",".join(queued)


def chapter_guide(player_id, value, reader):
    """Retire the native chapter prompt when the role has already played past it."""
    from proto import net_pb2 as pb
    from private_first_quest import STORY

    conn = reader if reader is not None else db.conn
    rows = dict(conn.execute("""SELECT chapter_id,chapter_blob FROM chapters
        WHERE player_id=? AND chapter_id IN (10000,10001)""", (player_id,)))
    if len(rows) != 2:
        return value
    prologue = pb.Chapter.FromString(rows[10000])
    first_chapter = pb.Chapter.FromString(rows[10001])
    if STORY not in prologue.rewarded_story_ids or 1000101 not in first_chapter.rewarded_story_ids:
        return value

    # Native BeginnerGuideKey is the completed ID list, a semicolon, then
    # the pending ID list. Chapter entry is authored as guide 1003.
    finished, _, pending = value.partition(";")
    done, opened = guide_ids(finished), guide_ids(pending)
    done["1003"] = None
    opened.pop("1003", None)
    return ",".join(done) + ";" + ",".join(opened)


def _ensure_table():
    db.conn.execute("""
        CREATE TABLE IF NOT EXISTS private_archive (
            player_id INTEGER NOT NULL,
            key TEXT NOT NULL,
            value TEXT NOT NULL,
            PRIMARY KEY (player_id, key)
        ) WITHOUT ROWID
    """)


def _execute(statement, params, reader=None):
    if reader is not None:
        return reader.execute(statement, params)
    try:
        return db.conn.execute(statement, params)
    except sqlite3.OperationalError as exc:
        if str(exc) != "no such table: private_archive":
            raise
        # Older saves create this table on first use. A rolled-back creation
        # or an externally restored database takes the same path on the next call.
        _ensure_table()
        return db.conn.execute(statement, params)


def get_value(player_id, key, reader=None):
    if len(key.encode("utf-8")) > MAX_KEY_BYTES:
        raise ValueError("Archive key too long")
    functional_guide = key in FUNCTION_GUIDES
    # Read both formats from one snapshot. A modern guide queue replaces the
    # old queue but cannot discard completions already recorded in either save.
    current, value = _execute("""
        SELECT a.value, CASE WHEN a.value IS NULL OR ?2 = 'BeginnerGuideKey' OR (?3 AND a.value = '') THEN
            (SELECT v FROM player_kv WHERE player_id=?1 AND ns='archive' AND k=?2) END
        FROM (SELECT 1) LEFT JOIN private_archive a ON a.player_id=?1 AND a.key=?2
        """, (player_id, key, functional_guide), reader).fetchone()
    if value is not None:
        if isinstance(value, bytes) and len(value) <= MAX_VALUE_BYTES:
            try:
                value = value.decode("utf-8")
            except UnicodeDecodeError:
                value = None
        if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_VALUE_BYTES:
            value = None
    if key == BEGINNER_GUIDE:
        value = _merge_guide_progress(value or "", current if current is not None else value or "")
    elif functional_guide:
        if current or value:
            return current or value
        if _completed_guides(player_id, key, reader) or _functional_guide_seen(player_id, key, reader):
            return GUIDE_SHOWN
        return ""
    elif current is not None:
        value = current
    if _completed_guides(player_id, key, reader):
        return "1" if key == "BlessingTreeTutotal" else _finished_value(value)
    if key == BEGINNER_GUIDE:
        return chapter_guide(player_id, value or "", reader)
    return value if value is not None else ("1" if key == "BlessingTreeTutotal" else "")


def set_value(player_id, key, value):
    if len(key.encode("utf-8")) > MAX_KEY_BYTES or len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ValueError("Archive key or value too long")
    # A still-open client can save its old prompt queue after redeeming full progress.
    if key in FUNCTION_GUIDES:
        value = value or get_value(player_id, key)
    elif _completed_guides(player_id, key):
        value = "1" if key == "BlessingTreeTutotal" else _finished_value(get_value(player_id, key), value)
    elif key == BEGINNER_GUIDE:
        value = _merge_guide_progress(get_value(player_id, key), value)
    if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ValueError("Archive value too long")
    changed = _execute(
        "UPDATE private_archive SET value = ? WHERE player_id = ? AND key = ?", (value, player_id, key)
    ).rowcount
    if changed:
        return value
    count, = db.conn.execute("SELECT count(*) FROM private_archive WHERE player_id = ?", (player_id,)).fetchone()
    if count >= MAX_KEYS:
        raise ValueError("Archive entry limit reached")
    db.conn.execute("INSERT INTO private_archive(player_id, key, value) VALUES (?, ?, ?)", (player_id, key, value))
    return value
