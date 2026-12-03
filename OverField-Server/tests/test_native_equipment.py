"""Exercise owned equipment instances through native private-realm TCP packets."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from test_game_realm import join, login
from test_native_gacha import call
from private_equipment import load, property_group
from private_dungeons import _table
from utils import db
from utils.pb_create import make_item
from utils.res_loader import res


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    one, two = (identity.create_profile(name) for name in ("装备主甲", "装备主乙"))
    host = LocalGameService(identity, root, resources, port=0)
    host.start()
    try:
        sock, _, pid = login(host.port, identity.issue_ticket(*one))
        peer, _, _ = login(host.port, identity.issue_ticket(*two))
        with sock, peer:
            join(sock)
            join(peer)
            def equipment(kind):
                cat = _table("Item", "item")
                tag = getattr(pb, "EBagItemTag_" + kind.title())
                for i in res["ReleasedEquipment"]["equipment_ids"]:
                    if cat[i]["new_bag_item_tag"] != tag:
                        continue
                    item = make_item(i, 1, pid)
                    if not item or item.main_item.WhichOneof("item") != kind:
                        continue
                    obj = getattr(item.main_item, kind)
                    cfg = property_group(kind, obj)
                    if cfg.get("strengthen_i_d") and cfg.get("disassemble_i_d"):
                        db.set_item_detail(pid, item.SerializeToString(), instance_id=obj.instance_id)
                        return obj.instance_id
                raise AssertionError("No suitable equipment")
            def stock(i, n):
                db.set_item_detail(pid, make_item(i, n, pid).SerializeToString(), item_id=i)
            def balance(i):
                return pb.ItemDetail.FromString(db.get_item_detail(pid, i)).main_item.base_item.num
            with host.lock, db.conn:
                weapon, armor, other = equipment("weapon"), equipment("armor"), equipment("weapon")
                retail = make_item(1302503, 1, pid, equipment_level=100)
                released = retail.main_item.weapon
                assert released.level == 100 and released.property_index == 11
                assert all(0 <= n <= 100 for n in (released.attack, released.damage_balance, released.critical_ratio))
                assert len(released.random_property) == 3
                assert all(p.property_type in (1, 3, 6, 7, 8) and 0 <= p.value <= 100 for p in released.random_property)
                assert make_item(1006006, 1, pid).main_item.weapon.durability == 1500
                db.set_item_detail(pid, retail.SerializeToString(), instance_id=released.instance_id)

                starter = make_item(1101100, 1, pid, equipment_level=99).main_item.weapon
                assert starter.level == starter.property_index == 1
                generated = make_item(2115002, 1, pid, equipment_level=97).main_item.armor
                assert (generated.level, generated.property_index) == (97, 10)
                assert 0 <= generated.main_property_val <= 100
                allowed = {0, 1, 2, 3, 5, 6, 7, 8, 34}
                assert len(generated.random_property) == 3
                assert all(a.property_type in allowed and 0 <= a.value <= 100 for a in generated.random_property)

                native = make_item(2115002, 1, pid, equipment_level=97)
                native_armor = native.main_item.armor
                native_armor.main_property_type = pb.EPropertyType_ExtHp
                native_armor.main_property_val = 91
                del native_armor.random_property[:]
                for name, rank in ((pb.EPropertyType_DefensePercent, 10),
                                   (pb.EPropertyType_CriticalDamagePercent, 26),
                                   (pb.EPropertyType_MaxHPPercent, 76)):
                    native_armor.random_property.add(property_type=name, value=rank)
                native_armor.strength_level = 2
                db.set_item_detail(pid, native.SerializeToString(), instance_id=native_armor.instance_id)

                old_armor_item = make_item(2115002, 1, pid, equipment_level=97)
                old_armor = old_armor_item.main_item.armor
                old_armor.main_property_type = pb.EPropertyType_ExtHp
                old_armor.main_property_val = 2400  # Authored level 90–99 bounds: 2358–2443 HP.
                old_armor.property_index = 1       # Numerically valid but for a different level band.
                old_armor.strength_level = 2
                old_armor.is_lock = True
                del old_armor.random_property[:]
                assert property_group("armor", old_armor)["strengthen_i_d"] == 1090
                db.set_item_detail(pid, old_armor_item.SerializeToString(), instance_id=old_armor.instance_id)
                db.conn.execute("INSERT INTO private_temp_pack VALUES(?,2,?)", (pid, old_armor_item.SerializeToString()))
                db.conn.execute("INSERT INTO realm_ground_items VALUES(?,1,1,897,?)",
                                (pid, pb.DropItem(index=897, items=[old_armor_item]).SerializeToString()))
                db.conn.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template,data) VALUES(?,1,1,897,1,?)",
                                (pid, pb.TreasureBoxData(index=897, rewards=[old_armor_item]).SerializeToString()))

                # Emulate an upgraded save whose original server wrote its three base values directly.
                old = make_item(1302503, 1, pid, equipment_level=100)
                legacy = old.main_item.weapon
                legacy.attack, legacy.damage_balance, legacy.critical_ratio = 4970, 50, 1
                legacy.property_index = 0
                legacy.strength_level, legacy.star, legacy.is_lock = 3, 2, True
                legacy.ClearField("random_property")
                db.set_item_detail(pid, old.SerializeToString(), instance_id=legacy.instance_id)
                db.conn.execute("INSERT INTO private_temp_pack VALUES(?,1,?)", (pid, old.SerializeToString()))
                db.conn.execute("INSERT INTO realm_ground_items VALUES(?,1,1,899,?)",
                                (pid, pb.DropItem(index=899, items=[old]).SerializeToString()))
                db.conn.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template,data) VALUES(?,1,1,899,1,?)",
                                (pid, pb.TreasureBoxData(index=899, rewards=[old]).SerializeToString()))
                db.conn.execute("INSERT INTO private_boxes(player_id,zone,dynamic,idx,template) VALUES(?,1,1,898,1)", (pid,))
                db.conn.execute("DELETE FROM realm_weapon_migrations")
                stone = make_item(20001, 1, pid)
                db.set_item_detail(pid, stone.SerializeToString(), item_id=20001)
                for i in (101, 205, 250, 270):
                    stock(i, 10000)
            assert call(peer, "WeaponStrength", 28, weapon_instance_id=weapon).status == pb.StatusCode_BAD_REQ
            for kind, key in (("weapon", weapon), ("armor", armor)):
                name = kind.title() + "Strength"
                item = load(pid, key, kind)
                group = property_group(kind, getattr(item.main_item, kind))
                rule = _table(kind.title(), kind + "_strengthen")[group["strengthen_i_d"]]
                costs = next(r for r in rule[kind + "_strengthen_group_info"] if r["level"] == 1)
                needs = costs[kind + "_strength_need_item"]
                with host.lock, db.conn:
                    for part in needs:
                        stock(part["need_item_i_d"], 10000)
                first = needs[0]["need_item_i_d"]
                before = balance(first)
                request = {kind + "_instance_id": key}
                result = call(sock, name, 31, **request)
                assert result.status == pb.StatusCode_OK and result.strength_level == 1, result
                assert balance(first) == before - sum(x["need_item_count"] for x in needs if x["need_item_i_d"] == first)
                assert call(sock, name, 31, **request) == result
                assert getattr(load(pid, key, kind).main_item, kind).strength_level == 1
            assert call(sock, "LockEquip", 32, instance_id=armor, equip_type=1).status == pb.StatusCode_OK
            assert call(sock, "LockEquip", 32, instance_id=armor, equip_type=1).status == pb.StatusCode_OK
            assert load(pid, armor, "armor").main_item.armor.is_lock
            assert call(sock, "EquipDisassemble", 33, armor_ids=[armor]).status == pb.StatusCode_BAD_REQ
            before = balance(101)
            inlay = call(sock, "WeaponInscriptionInlaid", 34, weapon_instance_id=weapon, inscription_id=20001)
            assert inlay.status == pb.StatusCode_OK and inlay.inscriptions[0].weapon_instance_id == weapon
            assert balance(101) == before - 1000 and load(pid, weapon, "weapon").main_item.weapon.inscription1 == 20001
            assert call(sock, "EquipDisassemble", 35, weapon_ids=[weapon]).status == pb.StatusCode_BAD_REQ
            with host.lock, db.conn:
                stock(205, 0)
            failed = call(sock, "WeaponInscriptionInlaid", 36, weapon_instance_id=other, inscription_id=20001)
            assert failed.status == pb.StatusCode_ITEM_NOT_ENOUGH and balance(101) == before - 1000
            assert load(pid, weapon, "weapon").main_item.weapon.inscription1 == 20001
            with host.lock, db.conn:
                stock(205, 2)
            assert call(sock, "WeaponInscriptionInlaid", 37, weapon_instance_id=other, inscription_id=20001).status == pb.StatusCode_OK
            assert not load(pid, weapon, "weapon").main_item.weapon.inscription1
            assert call(sock, "WeaponInscriptionRemove", 38, weapon_instance_id=other).status == pb.StatusCode_OK
            assert not load(pid, 20001, "inscription").main_item.inscription.weapon_instance_id
            worn = pb.Character.FromString(db.get_characters(pid)[0]).equipment_presets[0].weapon
            assert call(sock, "EquipDisassemble", 39, weapon_ids=[weapon, worn]).status == pb.StatusCode_BAD_REQ
            assert load(pid, weapon, "weapon")
            done = call(sock, "EquipDisassemble", 40, weapon_ids=[weapon])
            assert done.status == pb.StatusCode_OK and list(done.weapon_ids) == [weapon] and done.items
            assert not load(pid, weapon, "weapon")
        host.stop()
        host.start()
        assert load(pid, armor, "armor").main_item.armor.is_lock
        assert load(pid, armor, "armor").main_item.armor.strength_level == 1
        assert not load(pid, weapon, "weapon")
        fixed = load(pid, legacy.instance_id, "weapon").main_item.weapon
        assert (fixed.attack, fixed.damage_balance, fixed.critical_ratio) == (50, 50, 50)
        assert fixed.strength_level == 3 and fixed.star == 2 and fixed.is_lock
        assert fixed.level == 100 and fixed.property_index == 11 and len(fixed.random_property) == 3
        other_copies = (
            ("SELECT detail FROM private_temp_pack WHERE player_id=? AND slot=1", pb.ItemDetail, None),
            ("SELECT items FROM realm_ground_items WHERE player=? AND idx=899", pb.DropItem, "items"),
            ("SELECT data FROM private_boxes WHERE player_id=? AND idx=899", pb.TreasureBoxData, "rewards"),
        )
        for sql, message, field in other_copies:
            record = message.FromString(db.conn.execute(sql, (pid,)).fetchone()[0])
            item = getattr(record, field)[0] if field else record
            assert item.main_item.weapon == fixed
        assert db.conn.execute("SELECT data FROM private_boxes WHERE player_id=? AND idx=898", (pid,)).fetchone() == (None,)
        assert load(pid, released.instance_id, "weapon").main_item.weapon == released
        corrected = load(pid, old_armor.instance_id, "armor").main_item.armor
        assert (corrected.main_property_val, corrected.level, corrected.property_index) == (49, 97, 10)
        assert corrected.strength_level == 2 and corrected.is_lock and len(corrected.random_property) == 3
        assert load(pid, native_armor.instance_id, "armor").main_item.armor == native_armor
        armor_copies = (
            ("SELECT detail FROM private_temp_pack WHERE player_id=? AND slot=2", pb.ItemDetail, None),
            ("SELECT items FROM realm_ground_items WHERE player=? AND idx=897", pb.DropItem, "items"),
            ("SELECT data FROM private_boxes WHERE player_id=? AND idx=897", pb.TreasureBoxData, "rewards"),
        )
        for sql, message, field in armor_copies:
            record = message.FromString(db.conn.execute(sql, (pid,)).fetchone()[0])
            item = getattr(record, field)[0] if field else record
            assert item.main_item.armor == corrected
        sock, _, _ = login(host.port, identity.issue_ticket(*one))
        with sock:
            join(sock)
            received = call(sock,"GetWeapon",41).weapons
            assert next(item for item in received if item.instance_id == fixed.instance_id) == fixed
            armors = call(sock, "GetArmor", 42).armors
            assert next(item for item in armors if item.instance_id == corrected.instance_id) == corrected
        from private_weapon_stats import migrate
        migrate(db.conn)
        assert load(pid, fixed.instance_id, "weapon").main_item.weapon == fixed
        assert load(pid, corrected.instance_id, "armor").main_item.armor == corrected
    finally:
        host.stop()
    print("PASS native weapon and armor ranks, affixes, idempotent legacy gear migration, strengthening, inscriptions, disassembly and player isolation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        run(Path(temp), args.resources)
