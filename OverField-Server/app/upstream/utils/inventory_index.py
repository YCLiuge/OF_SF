"""Index inventory pages and templates while retaining protobufs as the source of truth."""
from contextlib import contextmanager

from proto.net_pb2 import ItemDetail


_DIRTY = """SELECT 1 FROM private_inventory_index WHERE player_id=? AND kind IS NULL LIMIT 1"""
_INVALIDATE = """INSERT INTO private_inventory_index(player_id, instance_id)
    VALUES (NEW.player_id, NEW.instance_id)
    ON CONFLICT(player_id, instance_id) DO UPDATE SET kind=NULL, template_id=NULL;"""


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


def committed_page(reader, player, kind, templates, start, end):
    # Pin the dirty check, total and blobs to one WAL snapshot. Only the writer repairs rows.
    with _savepoint(reader):
        if reader.execute(_DIRTY, (player,)).fetchone():
            return None
        return _select_page(reader, player, kind, templates, start, end)


def contains_template(conn, player, template):
    with _prepared(conn, player):
        return conn.execute("""SELECT 1 FROM private_inventory_index
            WHERE player_id=? AND template_id=? LIMIT 1""", (player, template)).fetchone() is not None
