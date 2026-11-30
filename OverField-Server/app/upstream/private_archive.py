"""Player-scoped in-game preferences with committed reads and transactional updates."""
import sqlite3

from utils import db

MAX_KEYS = 1024
MAX_KEY_BYTES = 256
MAX_VALUE_BYTES = 32768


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
        return current
    if value is not None:
        if isinstance(value, bytes) and len(value) <= MAX_VALUE_BYTES:
            try:
                value = value.decode("utf-8")
            except UnicodeDecodeError:
                value = None
        if isinstance(value, str) and len(value.encode("utf-8")) <= MAX_VALUE_BYTES:
            return value
    return "1" if key == "BlessingTreeTutotal" else ""


def set_value(player_id, key, value):
    if len(key.encode("utf-8")) > MAX_KEY_BYTES or len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        raise ValueError("Archive key or value too long")
    changed = _execute(
        "UPDATE private_archive SET value = ? WHERE player_id = ? AND key = ?", (value, player_id, key)
    ).rowcount
    if changed:
        return
    count, = db.conn.execute("SELECT count(*) FROM private_archive WHERE player_id = ?", (player_id,)).fetchone()
    if count >= MAX_KEYS:
        raise ValueError("Archive entry limit reached")
    db.conn.execute("INSERT INTO private_archive(player_id, key, value) VALUES (?, ?, ?)", (player_id, key, value))
