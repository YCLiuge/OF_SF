"""Compare indexed inventory reads with legacy scans after storage mutations."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from google.protobuf.message import DecodeError
from private_inventory import page, res
from private_shop import already_owned
from proto import net_pb2 as pb
from save_import_service import restore_prior
from utils import db, inventory_index


RPC = {
    "weapon": (pb.GetWeaponReq, pb.GetWeaponRsp, "weapons"),
    "armor": (pb.GetArmorReq, pb.GetArmorRsp, "armors"),
    "poster": (pb.GetPosterReq, pb.GetPosterRsp, "posters"),
    "pet": (pb.GetPetReq, pb.GetPetRsp, "pets"),
}
SYSTEMS = {
    "weapon": {101: {"new_weapon_system_type": 1}, 102: {"new_weapon_system_type": 2}},
    "armor": {201: {"new_weapon_system_type": 1}, 202: {"new_weapon_system_type": 2}},
}


def blob(kind, template, instance):
    detail = pb.ItemDetail()
    detail.main_item.item_id = template
    info = getattr(detail.main_item, kind)
    info.instance_id = instance
    if kind == "pet":
        info.item_id = 888
        detail.extras.add(item_id=777)
        detail.transformed_item.add(item_id=778)
    return detail.SerializeToString()


def compare_inventory(conn):
    for owner in (7, 8, 9):
        session = SimpleNamespace(player_id=owner)
        items = [pb.ItemDetail.FromString(raw).main_item for (raw,) in conn.execute(
            "SELECT item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id", (owner,)
        )]
        for kind, (request, response, field) in RPC.items():
            for system in ((0, 1, 2, 99) if kind in SYSTEMS else (0,)):
                entries = []
                for item in items:
                    if item.WhichOneof("item") != kind:
                        continue
                    if not system or SYSTEMS[kind].get(item.item_id, {}).get("new_weapon_system_type", 0) == system:
                        entries.append(getattr(item, kind))
                for start, end in ((0, 0), (0, 1), (1, 2), (1, 0), (1, 1), (2, 1), (99, 0), (2, 99)):
                    req = request(start_index=start, end_index=end)
                    if system:
                        req.weapon_system_type = system
                    actual = response()
                    actual.status = page(session, req, actual, kind)
                    expected = response(status=pb.StatusCode_BAD_REQ)
                    if not end or start <= end:
                        expected.status = pb.StatusCode_OK
                        expected.total_num = len(entries)
                        values = entries[start:end or len(entries)]
                        expected.end_index = min(start, len(entries)) + len(values)
                        getattr(expected, field).extend(values)
                    assert actual == expected, (owner, kind, system, start, end, actual, expected)
        for template in (0, 101, 102, 201, 202, 301, 401, 402, 403, 777, 778, 888, 999, 1000):
            expected = any(item.item_id == template for item in items)
            for tag in (pb.EBagItemTag_Weapon, pb.EBagItemTag_TreasureMap):
                assert already_owned(owner, template, tag) == expected, (owner, template, tag)


def run(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("""
            CREATE TABLE items_s (
                player_id INTEGER NOT NULL, instance_id INTEGER NOT NULL, item_detail_blob BLOB NOT NULL,
                PRIMARY KEY (player_id, instance_id)
            );
            CREATE TABLE claimed_rewards (
                player_id INTEGER NOT NULL, system TEXT NOT NULL, key TEXT NOT NULL,
                PRIMARY KEY (player_id, system, key)
            );
        """)
        original = blob("weapon", 101, 1)
        with conn:
            conn.executemany("INSERT INTO items_s VALUES (?,?,?)", [
                (7, 30, blob("weapon", 102, 3)),
                (7, 5, blob("weapon", 101, 999)),
                (7, 16, original),
                (7, 11, blob("armor", 202, 20)),
                (7, 25, blob("armor", 201, 23)),
                (7, 22, blob("poster", 301, 4)),
                (7, 12, blob("poster", 301, 50)),
                (7, 10, blob("pet", 401, 300)),
                (7, 19, blob("pet", 402, 2)),
                (7, 8, blob("weapon", 999, 100)),
                (7, 21, blob("armor", 999, 16)),
                (7, 24, pb.ItemDetail().SerializeToString()),
                (8, 5, blob("weapon", 102, 70)),
            ])
        inventory_index.setup(conn)
        with patch.multiple(db, conn=conn, db=SimpleNamespace(execute=conn.execute)), patch.object(
            res, "index", side_effect=lambda _name, kind: SYSTEMS[kind]
        ):
            compare_inventory(conn)
            # A realm with the initial equipment projection gains the shop index on restart.
            conn.execute("DROP INDEX private_inventory_template")
            inventory_index.setup(conn)
            assert conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE type='index' AND name='private_inventory_template'"
            ).fetchone()
            with conn:
                db.set_item_detail(7, blob("weapon", 101, 84), instance_id=49)
                db.set_item_detail(7, blob("armor", 202, 1), instance_id=16)
                db.set_item_detail(7, blob("pet", 403, 0), instance_id=54)
                db.del_item_detail(7, 30)
            compare_inventory(conn)
            with closing(sqlite3.connect(path)) as external:
                with external:
                    external.execute("INSERT OR REPLACE INTO items_s VALUES (?,?,?)", (7, 16, blob("weapon", 102, 3)))
                    external.execute("INSERT INTO items_s VALUES (?,?,?)", (8, 10, blob("pet", 402, 177)))
                    external.execute("UPDATE items_s SET item_detail_blob=? WHERE player_id=7 AND instance_id=19",
                                     (blob("pet", 403, 333),))
                    external.execute("UPDATE items_s SET item_detail_blob=? WHERE player_id=7 AND instance_id=11",
                                     (blob("pet", 401, 5),))
                    external.execute("UPDATE items_s SET item_detail_blob=? WHERE player_id=7 AND instance_id=49",
                                     (blob("weapon", 102, 85),))
                    external.execute("UPDATE items_s SET item_detail_blob=? WHERE player_id=7 AND instance_id=8",
                                     (blob("armor", 201, 99),))
                    external.execute("UPDATE items_s SET player_id=8,instance_id=30 WHERE player_id=7 AND instance_id=25")
                    external.execute("DELETE FROM items_s WHERE player_id=7 AND instance_id=22")
                assert already_owned(8, 402, pb.EBagItemTag_TreasureMap)
                assert not already_owned(7, 402, pb.EBagItemTag_Weapon)
                compare_inventory(conn)
                with external:
                    restore_prior(external, 7, "items_s", 16, original)
                    restore_prior(external, 8, "items_s", 10, None)
                    external.execute("INSERT INTO items_s VALUES (?,?,?)", (9, 100, blob("weapon", 101, 4)))
                compare_inventory(conn)
                external.execute("DELETE FROM items_s WHERE player_id=9")
                external.rollback()
                compare_inventory(conn)

                with external:
                    external.execute("INSERT INTO items_s VALUES (?, ?, ?)", (7, 99999, b"\xff"))
                assert already_owned(7, 101, pb.EBagItemTag_Weapon)
                try:
                    already_owned(7, 1000, pb.EBagItemTag_Weapon)
                except DecodeError:
                    pass
                else:
                    raise AssertionError("A malformed row must still fail an otherwise absent search")


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory) / "game.sqlite")
    print("PASS equipment and pet pages, shop ownership, direct SQL changes, and import undo.")
