"""Persist the per-result grant shown to a private player alongside the native draw history."""
import json


MIN_CACHED_DRAWS = 1024


def setup(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS private_gacha_rewards (
        record_id INTEGER PRIMARY KEY REFERENCES gacha_record(id) ON DELETE CASCADE,
        origin TEXT NOT NULL CHECK(origin IN ('draw','tutorial','legacy_repair')),
        is_new INTEGER NOT NULL CHECK(is_new IN (0,1)),
        extras TEXT NOT NULL)""")
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name='private_gacha_counts'").fetchone():
        return
    conn.execute("SAVEPOINT recruit_counts")
    try:
        conn.execute("""CREATE TABLE private_gacha_counts (
            player INTEGER NOT NULL, pool INTEGER NOT NULL, pulls INTEGER NOT NULL,
            PRIMARY KEY(player,pool)) WITHOUT ROWID""")
        conn.execute("""INSERT INTO private_gacha_counts
            SELECT player_id,gacha_id,count(*) FROM gacha_record
            GROUP BY player_id,gacha_id HAVING count(*)>=?""", (MIN_CACHED_DRAWS,))
        # REPLACE can remove a row without firing its DELETE trigger. Invalidate
        # its old group before a key conflict, including when the writer used IGNORE.
        conn.execute("""CREATE TRIGGER recruit_before_insert BEFORE INSERT ON gacha_record
            WHEN EXISTS (SELECT 1 FROM gacha_record WHERE id=NEW.id) BEGIN
            DELETE FROM private_gacha_counts WHERE (player,pool) =
                (SELECT player_id,gacha_id FROM gacha_record WHERE id=NEW.id);
            END""")
        conn.execute("""CREATE TRIGGER recruit_insert AFTER INSERT ON gacha_record BEGIN
            UPDATE private_gacha_counts SET pulls=pulls+1 WHERE player=NEW.player_id AND pool=NEW.gacha_id;
            END""")
        conn.execute("""CREATE TRIGGER recruit_delete AFTER DELETE ON gacha_record BEGIN
            DELETE FROM private_gacha_counts WHERE player=OLD.player_id AND pool=OLD.gacha_id;
            END""")
        conn.execute("""CREATE TRIGGER recruit_update BEFORE UPDATE ON gacha_record
            WHEN (OLD.id,OLD.player_id,OLD.gacha_id) != (NEW.id,NEW.player_id,NEW.gacha_id)
            BEGIN
                DELETE FROM private_gacha_counts WHERE (player,pool) IN
                    ((OLD.player_id,OLD.gacha_id),(NEW.player_id,NEW.gacha_id));
                DELETE FROM private_gacha_counts WHERE (player,pool) =
                    (SELECT player_id,gacha_id FROM gacha_record WHERE id=NEW.id);
            END""")
    except BaseException:
        conn.execute("ROLLBACK TO recruit_counts")
        raise
    finally:
        conn.execute("RELEASE recruit_counts")


def total(conn, player, pool):
    # Short and invalidated histories use the existing covering index.
    return conn.execute("""SELECT coalesce(
        (SELECT pulls FROM private_gacha_counts WHERE player=?1 AND pool=?2),
        (SELECT count(*) FROM gacha_record WHERE player_id=?1 AND gacha_id=?2))""", (player, pool)).fetchone()[0]


def learn_total(conn, player, pool, count):
    # The draw already read this exact total inside its write transaction.
    if count >= MIN_CACHED_DRAWS:
        conn.execute("INSERT OR IGNORE INTO private_gacha_counts VALUES(?,?,?)", (player, pool, count))


def store(conn, record_id, origin, is_new, credits):
    # Quantities here are per result. PackNotice carries absolute balances.
    encoded = json.dumps(list(credits), separators=(",", ":"))
    conn.execute("INSERT INTO private_gacha_rewards(record_id,origin,is_new,extras) VALUES(?,?,?,?)",
                 (record_id, origin, int(is_new), encoded))


def record(db, player, banner, delta, origin="draw"):
    if not db.conn.in_transaction:
        raise RuntimeError("Recruit reward and history must share the gameplay transaction")
    record_id = db.add_gacha_record(player, banner, delta.main_item.item_id)
    store(db.conn, record_id, origin, delta.main_item.is_new,
          ((item.item_id, item.base_item.num) for item in (*delta.transformed_item, *delta.extras)))
