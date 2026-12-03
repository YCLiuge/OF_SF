"""Open the authoritative game database and initialize the shared private-realm tables."""
from collections import deque
from contextlib import contextmanager
import os
import sqlite3

from config import Config
from utils import db


class WalReaders:
    """A fixed number of read-only connections to the live game file, with no waiting queue."""
    def __init__(self, path):
        self._idle = deque()
        if Config.IN_MEMORY or db.conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            return
        count = int(os.environ.get("OF_GAME_WAL_READERS", "4"))
        if not 1 <= count <= 64:
            raise ValueError("OF_GAME_WAL_READERS must be in 1..64")
        mmap_mib = int(os.environ.get("OF_GAME_DB_MMAP_MIB", "0"))
        for _ in range(count):
            try:
                reader = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0,
                                         isolation_level=None, check_same_thread=False,
                                         cached_statements=256)
                if mmap_mib > 0:
                    reader.execute(f"PRAGMA main.mmap_size = {mmap_mib * 1048576}")
            except sqlite3.Error:
                break
            self._idle.append(reader)

    @contextmanager
    def borrow(self):
        try:
            reader = self._idle.pop()
        except IndexError:
            yield None
            return
        try:
            yield reader
        finally:
            self._idle.append(reader)

    def close(self):
        # Game workers have already left before shutdown closes the readers.
        while self._idle:
            self._idle.pop().close()


def open_game_database(identity, data_dir):
    Config.DB_PATH = str(data_dir / "game.sqlite")
    from realm_accounts import initialize
    initialize(identity)
    db.init()
    db.conn.execute("ATTACH DATABASE ? AS authority",(str(identity.path),))
    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS private_slots (
            player_id INTEGER PRIMARY KEY AUTOINCREMENT, slot TEXT NOT NULL UNIQUE);
        CREATE TABLE IF NOT EXISTS private_poses (
            player_id INTEGER NOT NULL, scene INTEGER NOT NULL, pos BLOB NOT NULL, rot BLOB NOT NULL,
            PRIMARY KEY(player_id,scene));
        CREATE TABLE IF NOT EXISTS player_kv (
            player_id INTEGER NOT NULL, ns TEXT NOT NULL, k TEXT NOT NULL, v BLOB,
            PRIMARY KEY(player_id,ns,k), FOREIGN KEY(player_id) REFERENCES players(player_id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS claimed_rewards (
            player_id INTEGER NOT NULL, system TEXT NOT NULL, key TEXT NOT NULL, claim_time INTEGER DEFAULT 0,
            PRIMARY KEY(player_id,system,key), FOREIGN KEY(player_id) REFERENCES players(player_id) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS supply_box (
            player_id INTEGER PRIMARY KEY REFERENCES players(player_id), next_reward_time INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS private_wishes (
            player_id INTEGER NOT NULL REFERENCES players(player_id), shop INTEGER NOT NULL,
            grid INTEGER NOT NULL, pool INTEGER NOT NULL, created INTEGER NOT NULL,
            PRIMARY KEY(player_id,shop,grid));
        CREATE TABLE IF NOT EXISTS private_boxes (
            player_id INTEGER NOT NULL REFERENCES players(player_id), zone INTEGER NOT NULL, dynamic INTEGER NOT NULL,
            idx INTEGER NOT NULL, template INTEGER NOT NULL, data BLOB, refresh INTEGER DEFAULT 0, claimed INTEGER DEFAULT 0,
            PRIMARY KEY(player_id,zone,dynamic,idx));
        CREATE TABLE IF NOT EXISTS private_locations (
            player_id INTEGER PRIMARY KEY, scene INTEGER NOT NULL);
    """)
    from private_world_levels import normalize_saved_levels
    normalize_saved_levels(db.conn)
    import realm_mail
    realm_mail.schema(db.conn, attached=True)
    db.conn.execute("""CREATE TABLE IF NOT EXISTS realm_mail_cursor (
        player_id INTEGER PRIMARY KEY, last_batch INTEGER NOT NULL)""")
    from private_activity_fragments import setup as setup_activity_fragments
    setup_activity_fragments(db.conn)
    from private_boxes import setup_material_schema
    setup_material_schema(db.conn)
    import private_abyss
    private_abyss.setup()
    from private_secondary_password import setup as setup_secondary_password
    setup_secondary_password(db.conn)
    from private_redemption import setup as setup_redemption
    setup_redemption()
    import realm_reports
    realm_reports.setup(db.conn)
    from private_character_life import setup as setup_character_life
    setup_character_life()
    from private_photos import setup as setup_photos
    setup_photos(db.conn)
    from private_field_activities import setup as setup_field_activities
    setup_field_activities(db.conn)
    from private_ground_loot import setup as setup_ground_loot
    setup_ground_loot(db.conn)
    from private_encounter_gifts import setup as setup_encounter_gifts
    setup_encounter_gifts(db.conn)
