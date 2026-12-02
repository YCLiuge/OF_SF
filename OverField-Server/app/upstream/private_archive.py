"""Player-scoped in-game preferences with committed reads and transactional updates."""
import sqlite3

from utils import db

MAX_KEYS = 1024
MAX_KEY_BYTES = 256
MAX_VALUE_BYTES = 32768
# Guide.bytes, November 7 PC release, AllGuideDatas.guide.datas[*].i_d.
NATIVE_GUIDES = ("1001", "1002", "1003")


def guide_ids(value):
    return dict.fromkeys(str(int(x)) for x in value.split(",")
                         if len(x) <= 10 and x.isascii() and x.isdecimal() and 0 < int(x) <= 2147483647)


def _completed_guides(player, key, reader=None):
    if key not in ("BeginnerGuideKey", "BlessingTreeTutotal"):
        return False
    conn = reader if reader is not None else db.conn
    return bool(conn.execute("SELECT 1 FROM player_kv WHERE player_id=? AND ns='profile' AND k='guides_completed'",
                             (player,)).fetchone())


def _finished_value(*values):
    done = {}
    for value in values:
        finished, _, pending = (value or "").partition(";")
        done.update(guide_ids(finished))
        done.update(guide_ids(pending))
    done.update(dict.fromkeys(NATIVE_GUIDES))
    return ",".join(done) + ";"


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
    # Both formats are read from one SQLite snapshot. An empty modern value
    # overrides a legacy entry, and only the legacy format accepts UTF-8 blobs.
    current, value = _execute("""
        SELECT a.value, CASE WHEN a.value IS NULL THEN
            (SELECT v FROM player_kv WHERE player_id=?1 AND ns='archive' AND k=?2) END
        FROM (SELECT 1) LEFT JOIN private_archive a ON a.player_id=?1 AND a.key=?2
        """, (player_id, key), reader).fetchone()
    if current is not None:
        value = current
    elif value is not None:
        if isinstance(value, bytes) and len(value) <= MAX_VALUE_BYTES:
            try:
                value = value.decode("utf-8")
            except UnicodeDecodeError:
                value = None
        if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_VALUE_BYTES:
            value = None
    if _completed_guides(player_id, key, reader):
        return "1" if key == "BlessingTreeTutotal" else _finished_value(value)
    if key == "BeginnerGuideKey":
        return chapter_guide(player_id, value or "", reader)
    return value if value is not None else ("1" if key == "BlessingTreeTutotal" else "")


def set_value(player_id, key, value):
    if len(key.encode("utf-8")) > MAX_KEY_BYTES or len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ValueError("Archive key or value too long")
    # A still-open client can save its old prompt queue after redeeming full progress.
    if _completed_guides(player_id, key):
        value = "1" if key == "BlessingTreeTutotal" else _finished_value(get_value(player_id, key), value)
        if len(value) > MAX_VALUE_BYTES:
            raise ValueError("Archive value too long")
    changed = _execute(
        "UPDATE private_archive SET value = ? WHERE player_id = ? AND key = ?", (value, player_id, key)
    ).rowcount
    if changed:
        return
    count, = db.conn.execute("SELECT count(*) FROM private_archive WHERE player_id = ?", (player_id,)).fetchone()
    if count >= MAX_KEYS:
        raise ValueError("Archive entry limit reached")
    db.conn.execute("INSERT INTO private_archive(player_id, key, value) VALUES (?, ?, ?)", (player_id, key, value))
