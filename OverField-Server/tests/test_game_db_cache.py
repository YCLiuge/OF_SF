"""Check the SQLite page-cache budget on the connections used by a running realm."""
import argparse
from contextlib import closing, ExitStack
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from config import Config
from local_game_service import LocalGameService
from local_identity import LocalIdentity
from utils import db


def run(root, resources):
    with closing(sqlite3.connect(":memory:")) as reference:
        library_cache = reference.execute("PRAGMA main.cache_size").fetchone()[0]
        library_temp = reference.execute("PRAGMA temp_store").fetchone()[0]
    for setting in (None, "2000", "1", "2147483647"):
        with patch.dict(os.environ):
            if setting is None:
                os.environ.pop("OF_GAME_DB_CACHE_KIB", None)
            else:
                os.environ["OF_GAME_DB_CACHE_KIB"] = setting
            identity = LocalIdentity(root / "identity.sqlite3")
            realm = LocalGameService(identity, root, resources, port=0)
            realm.start()
            try:
                with realm.lock, ExitStack() as stack:
                    conn = db.conn
                    assert not conn.in_transaction
                    assert conn.execute("PRAGMA main.cache_size").fetchone() == (-int(setting or "32768"),)
                    assert conn.execute("PRAGMA main.synchronous").fetchone() == (2,)
                    assert conn.execute("PRAGMA main.journal_mode").fetchone() == ("wal",)
                    assert conn.execute("PRAGMA authority.cache_size").fetchone() == (library_cache,)
                    assert conn.execute("PRAGMA temp_store").fetchone() == (library_temp,)
                    readers = [stack.enter_context(realm.readers.borrow()) for _ in range(4)]
                    for reader in readers:
                        assert reader.execute("PRAGMA main.cache_size").fetchone() == (library_cache,)
                        assert reader.execute("PRAGMA temp_store").fetchone() == (library_temp,)
                    conn.execute("INSERT INTO private_slots(slot) VALUES ('cache-transaction-test')")
                    lookup = "SELECT 1 FROM private_slots WHERE slot='cache-transaction-test'"
                    assert conn.in_transaction and readers[0].execute(lookup).fetchone() is None
                    conn.rollback()
                    assert conn.execute(lookup).fetchone() is None
            finally:
                realm.stop()

    unused = root / "invalid.sqlite"
    for invalid in ("0", "-1", "2147483648", "1.5", "abc"):
        with patch.dict(os.environ, OF_GAME_DB_CACHE_KIB=invalid), patch.object(Config, "DB_PATH", str(unused)):
            try:
                db.init()
            except ValueError as err:
                assert "OF_GAME_DB_CACHE_KIB" in str(err)
            else:
                raise AssertionError(f"Accepted invalid cache size {invalid!r}")
            assert not unused.exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as tmp:
        run(Path(tmp), parser.parse_args().resources)
    print("PASS writer cache defaults/overrides, independent readers/authority, durable mode and rollback.")
