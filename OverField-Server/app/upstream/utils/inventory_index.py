"""Index inventory pages and templates while retaining protobufs as the source of truth."""
from contextlib import contextmanager

from proto.net_pb2 import ItemDetail


_DIRTY = """SELECT 1 FROM private_inventory_index WHERE player_id=? AND kind IS NULL LIMIT 1"""
_INVALIDATE = """INSERT INTO private_inventory_index(player_id, instance_id)
    VALUES (NEW.player_id, NEW.instance_id)
    ON CONFLICT(player_id, instance_id) DO UPDATE SET kind=NULL, template_id=NULL;"""
_REVISION_TRIGGERS = ("private_inventory_revision_insert", "private_inventory_revision_update",
                      "private_inventory_revision_delete")
_NEW_REVISION = """INSERT INTO private_inventory_revision(player_id, token) VALUES (NEW.player_id, randomblob(16))
    ON CONFLICT(player_id) DO UPDATE SET token=excluded.token;"""


@contextmanager
def _savepoint(conn):
    conn.execute("SAVEPOINT inventory_index")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO inventory_index")
        raise
    finally:
        conn.execute("RELEASE inventory_index")


def _setup_projection(conn):
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name='private_inventory_index'").fetchone():
        return
    # Seed existing keys once. Their protobufs are decoded when the owner first uses the index.
    # The persistent triggers use only built-in SQL so backup, restore and direct
    # edits work with any SQLite connection.
    with _savepoint(conn):
        conn.execute("""CREATE TABLE private_inventory_index (
            player_id INTEGER NOT NULL, instance_id INTEGER NOT NULL, kind TEXT, template_id INTEGER,
            PRIMARY KEY(player_id, instance_id)) WITHOUT ROWID""")
        conn.execute("""CREATE INDEX private_inventory_page
            ON private_inventory_index(player_id, kind, instance_id, template_id)""")
        conn.execute(f"""CREATE TRIGGER private_inventory_insert AFTER INSERT ON items_s BEGIN
            {_INVALIDATE}
        END""")
        conn.execute(f"""CREATE TRIGGER private_inventory_update
            AFTER UPDATE OF player_id, instance_id, item_detail_blob ON items_s
            WHEN OLD.player_id IS NOT NEW.player_id OR OLD.instance_id IS NOT NEW.instance_id
                OR OLD.item_detail_blob IS NOT NEW.item_detail_blob
            BEGIN
                DELETE FROM private_inventory_index
                WHERE player_id=OLD.player_id AND instance_id=OLD.instance_id
                    AND (OLD.player_id IS NOT NEW.player_id OR OLD.instance_id IS NOT NEW.instance_id);
                {_INVALIDATE}
            END""")
        conn.execute("""CREATE TRIGGER private_inventory_delete AFTER DELETE ON items_s BEGIN
            DELETE FROM private_inventory_index
            WHERE player_id=OLD.player_id AND instance_id=OLD.instance_id;
        END""")
        conn.execute("""INSERT INTO private_inventory_index(player_id, instance_id)
            SELECT player_id, instance_id FROM items_s""")


def setup(conn):
    _setup_projection(conn)
    # Dirty rows enter this index only after their template ID is decoded.
    conn.execute("""CREATE INDEX IF NOT EXISTS private_inventory_template
        ON private_inventory_index(player_id, template_id) WHERE template_id IS NOT NULL""")


def configure_revisions(conn, enabled):
    """Install tracking on the writer before starting workers. Old saves need no row backfill."""
    if not enabled:
        if conn.execute("SELECT 1 FROM sqlite_schema WHERE name=?", (_REVISION_TRIGGERS[0],)).fetchone():
            with _savepoint(conn):
                for name in _REVISION_TRIGGERS:
                    conn.execute(f"DROP TRIGGER IF EXISTS {name}")
                conn.execute("DELETE FROM private_inventory_epoch")
        return
    with _savepoint(conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS private_inventory_epoch (
            id INTEGER PRIMARY KEY CHECK(id=1), token BLOB NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS private_inventory_revision (
            player_id INTEGER PRIMARY KEY, token BLOB NOT NULL)""")
        # Every startup, including the first startup after restoring a backup, gets its own epoch.
        conn.execute("INSERT OR REPLACE INTO private_inventory_epoch VALUES (1, randomblob(16))")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {_REVISION_TRIGGERS[0]} AFTER INSERT ON items_s BEGIN
            {_NEW_REVISION}
        END""")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {_REVISION_TRIGGERS[1]}
            AFTER UPDATE OF player_id, instance_id, item_detail_blob ON items_s
            WHEN OLD.player_id IS NOT NEW.player_id OR OLD.instance_id IS NOT NEW.instance_id
                OR OLD.item_detail_blob IS NOT NEW.item_detail_blob
            BEGIN
                INSERT INTO private_inventory_revision(player_id, token)
                    SELECT OLD.player_id, randomblob(16) WHERE OLD.player_id IS NOT NEW.player_id
                    ON CONFLICT(player_id) DO UPDATE SET token=excluded.token;
                {_NEW_REVISION}
            END""")
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {_REVISION_TRIGGERS[2]} AFTER DELETE ON items_s BEGIN
            INSERT INTO private_inventory_revision(player_id, token) VALUES (OLD.player_id, randomblob(16))
            ON CONFLICT(player_id) DO UPDATE SET token=excluded.token;
        END""")


def role_revision(conn, player):
    row = conn.execute("""SELECT e.token, r.token FROM private_inventory_epoch e
        LEFT JOIN private_inventory_revision r ON r.player_id=? WHERE e.id=1""", (player,)).fetchone()
    return row[0] + (row[1] or bytes(16)) if row else None


def _refresh(conn, player):
    # Fetch each batch before changing its index keys.
    while rows := conn.execute("""SELECT p.instance_id, i.item_detail_blob
        FROM private_inventory_index p JOIN items_s i USING(player_id, instance_id)
        WHERE p.player_id=? AND p.kind IS NULL LIMIT 256""", (player,)).fetchall():
        updates = []
        for instance, blob in rows:
            info = ItemDetail.FromString(blob).main_item
            updates.append((info.WhichOneof("item") or "", info.item_id, player, instance))
        conn.executemany("""UPDATE private_inventory_index SET kind=?, template_id=?
            WHERE player_id=? AND instance_id=?""", updates)


def _select_page(conn, player, kind, templates, start, end):
    if templates == ():
        return 0, ()
    where = "player_id=? AND kind=?"
    args = (player, kind)
    if templates is not None:
        where += " AND template_id IN (" + ",".join("?" for _ in templates) + ")"
        args += templates
    total, = conn.execute(f"SELECT COUNT(*) FROM private_inventory_index WHERE {where}", args).fetchone()
    limit = min(end or total, total) - start
    if limit <= 0:
        return total, ()
    rows = conn.execute(f"""SELECT i.item_detail_blob
        FROM (SELECT player_id, instance_id FROM private_inventory_index WHERE {where}
              ORDER BY instance_id LIMIT ? OFFSET ?) p
        JOIN items_s i USING(player_id, instance_id) ORDER BY p.instance_id""",
        (*args, limit, start)).fetchall()
    return total, rows


@contextmanager
def _prepared(conn, player):
    nested = conn.in_transaction
    with _savepoint(conn):
        pending = conn.execute(_DIRTY, (player,)).fetchone()
        if pending and nested:
            _refresh(conn, player)
        if not pending or nested:
            yield
            return

    # Acquire the write lock before reading dirty blobs. A direct SQLite writer
    # may have committed since the earlier read snapshot.
    conn.execute("BEGIN IMMEDIATE")
    with conn:
        _refresh(conn, player)
        yield


def page(conn, player, kind, templates, start, end):
    with _prepared(conn, player):
        return _select_page(conn, player, kind, templates, start, end)


def committed_page(reader, player, kind, templates, start, end, *, with_revision=False):
    # Pin the revision, dirty check, total and blobs to one WAL snapshot. Only the writer repairs rows.
    with _savepoint(reader):
        if reader.execute(_DIRTY, (player,)).fetchone():
            return None
        result = _select_page(reader, player, kind, templates, start, end)
        if with_revision:
            revision = role_revision(reader, player)
            return (revision, result) if revision is not None else None
        return result


def contains_template(conn, player, template):
    with _prepared(conn, player):
        return conn.execute("""SELECT 1 FROM private_inventory_index
            WHERE player_id=? AND template_id=? LIMIT 1""", (player, template)).fetchone() is not None
