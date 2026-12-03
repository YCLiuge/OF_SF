"""Persist 1.1.12 exploration slots and transfer items into the character's ordinary inventory."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
from utils import db, inventory_index


def initialize():
    existing = db.conn.execute("SELECT sql FROM sqlite_schema WHERE name='private_temp_pack'").fetchone()
    old = existing and "CHECK(slot >= 0)" in existing[0]
    if old:
        if not db.conn.in_transaction:
            db.conn.execute("BEGIN")
        db.conn.execute("ALTER TABLE private_temp_pack RENAME TO private_temp_pack_zero_based")
    db.conn.execute("""CREATE TABLE IF NOT EXISTS private_temp_pack (
        player_id INTEGER NOT NULL REFERENCES players(player_id) ON DELETE CASCADE,
        slot INTEGER NOT NULL CHECK(slot >= 1), detail BLOB NOT NULL,
        PRIMARY KEY(player_id,slot)) WITHOUT ROWID""")
    if old:
        for pid,slot,blob in db.conn.execute("SELECT player_id,slot,detail FROM private_temp_pack_zero_based"):
            item = pb.ItemDetail.FromString(blob)
            item.main_item.temp_pack_index = slot+1
            db.conn.execute("INSERT INTO private_temp_pack VALUES(?,?,?)",(pid,slot+1,item.SerializeToString()))
        db.conn.execute("DROP TABLE private_temp_pack_zero_based")


_bag_abilities = None


def capacity(player):
    global _bag_abilities
    base = int(res.index("GlobalConfig", "config", "key")["Player_BattleBag_Max_Count"]["values"][0])
    abilities = res.index("PlayerAbility", "player_ability")
    if _bag_abilities is None or _bag_abilities[0] is not abilities:
        bonuses = {key: int(row["para"]) for key, row in abilities.items()
                   if row.get("new_unlock_ability_type") == 103}
        _bag_abilities = (abilities, bonuses, ",".join("?" for _ in bonuses))
    _, bonuses, placeholders = _bag_abilities
    for key, blob in db.conn.execute(
        f"SELECT item_id,item_detail_blob FROM items WHERE player_id=? AND item_id IN ({placeholders})",
        (player, *bonuses)):
        copies = pb.ItemDetail.FromString(blob).main_item.base_item.num
        base += bonuses[key] * max(0, copies)

    from private_equipment import load
    equipped, = db.get_players_info(player, "pet_instance_id")
    item = load(player, equipped, "pet")
    if item:
        pet = item.main_item.pet
        nature = res.index("Pet", "nature").get(pet.nature_id, {})
        integrity = res.index("Pet", "completeness").get(pet.integrity_id, {})
        if nature.get("new_skilled_buff_type") == 5:
            bonus = nature["skilled_buff_value"][0] * (10000 + integrity.get("positive_effect", 0))
            base += base * bonus // 100000000
        elif nature.get("new_lack_buff_type") == 5:
            penalty = nature["lack_buff_value"][0] * (20000 - integrity.get("reverse_effect", 0))
            base -= base * penalty // 100000000
    return min(2**31 - 1, base)


def slots(player):
    return {index: pb.ItemDetail.FromString(data) for index, data in db.conn.execute(
        "SELECT slot,detail FROM private_temp_pack WHERE player_id=? ORDER BY slot", (player,))}


def replace_slots(player, held):
    db.conn.execute("DELETE FROM private_temp_pack WHERE player_id=?", (player,))
    db.conn.executemany("INSERT INTO private_temp_pack(player_id,slot,detail) VALUES (?,?,?)",
                        ((player,index,item.SerializeToString()) for index,item in held.items()))


def fill_pack(pack, held, player):
    pack.max_size = capacity(player)
    for index in sorted(held):
        pack.item_infos.add().CopyFrom(held[index].main_item)


def compact(entries):
    held=dict(enumerate(entries,1))
    for index,item in held.items():
        item.main_item.temp_pack_index=index
    return held


def append_slots(held, item, limit):
    """Plan against an in-memory copy. On overflow nothing has been written."""
    info = item.main_item
    base = info.WhichOneof("item") == "base_item"
    remaining = info.base_item.num if base else 1
    added = []
    def record(index, count):
        entry = pb.ItemDetail()
        entry.CopyFrom(item)
        entry.pack_type = pb.ItemDetail.PackType_TempPack
        entry.main_item.temp_pack_index = index
        if base:
            entry.main_item.base_item.num = count
        added.append(entry)
        return entry
    stack_limit = res.index("Item","item")[info.item_id].get("stack_count") or 1
    if remaining < 1:
        raise ValueError("Empty item in exploration rewards")
    if base and stack_limit > 1:
        for index, entry in held.items():
            other = entry.main_item
            if other.item_id == info.item_id and other.WhichOneof("item") == "base_item":
                count = min(remaining, max(0, stack_limit - other.base_item.num))
                if count:
                    record(index,count)
                    other.base_item.num += count
                    remaining -= count
    for index in range(1,limit+1):
        if not remaining:
            break
        if index in held:
            continue
        count = min(remaining, stack_limit) if base else 1
        held[index] = pb.ItemDetail()
        held[index].CopyFrom(record(index,count))
        remaining -= count
    return None if remaining else added


class StockOverflow(ValueError):
    pass


def deposit(player, source):
    item = pb.ItemDetail.FromString(source.SerializeToString())
    item.pack_type = pb.ItemDetail.PackType_Inventory
    info = item.main_item
    info.ClearField("temp_pack_index")
    kind = info.WhichOneof("item")
    if kind in ("weapon","armor"):
        instance = getattr(info,kind).instance_id
        if not instance or db.get_item_detail(player,instance_id=instance):
            raise ValueError("An equipment instance must be new to its owner's inventory")
        db.set_item_detail(player,item.SerializeToString(),instance_id=instance)
    elif kind in ("base_item","outfit"):
        previous = db.get_item_detail(player,info.item_id)
        if kind == "base_item":
            quantity = info.base_item.num
            if previous:
                quantity += pb.ItemDetail.FromString(previous).main_item.base_item.num
            if quantity > 0xffffffff:
                raise StockOverflow()
            info.base_item.num = quantity
        elif previous:
            return pb.ItemDetail.FromString(previous)
        db.set_item_detail(player,item.SerializeToString(),item_id=info.item_id)
    else:
        raise ValueError("Unsupported exploration reward")
    return item


def deposit_batch(player, items):
    db.conn.execute("SAVEPOINT temp_pack_deposit")
    try:
        return [deposit(player, item) for item in items]
    except StockOverflow:
        db.conn.execute("ROLLBACK TO temp_pack_deposit")
        return None
    except BaseException:
        db.conn.execute("ROLLBACK TO temp_pack_deposit")
        raise
    finally:
        db.conn.execute("RELEASE temp_pack_deposit")


def publish(session, items, clear=False, *, limit=None):
    notice = pb.PackNotice(status=pb.StatusCode_OK, temp_pack_max_size=limit if limit is not None else capacity(session.player_id),
                           is_clear_temp_pack=clear)
    notice.items.extend(items)
    session.send(MsgId.PackNotice, notice, 0)


def restore_pack(session):
    held = slots(session.player_id)
    limit = capacity(session.player_id)
    # The native client clears the bag after applying the items in a notice.
    publish(session, (), clear=True, limit=limit)
    if held:
        publish(session, held.values(), limit=limit)


def receive(session, items, response_items, *, pack=None):
    """Apply a loot batch in the caller's gameplay transaction."""
    tags = res.index("Item", "item_tag", "new_tag")
    pid = session.player_id
    outside = session.dungeon[0] or session.scene_id != 9999
    held = slots(pid)
    limit = capacity(pid)
    direct, acquired = [], []
    changed_slots = set()
    for item in items:
        copy = pb.ItemDetail()
        copy.CopyFrom(item)
        if outside and tags.get(copy.main_item.item_tag, {}).get("in_battle_bag"):
            placed = append_slots(held, copy, limit)
            if placed is None:
                return pb.StatusCode_Temp_Pack_Is_Full
            acquired.extend(placed)
            changed_slots.update(entry.main_item.temp_pack_index for entry in placed)
        else:
            copy.pack_type = pb.ItemDetail.PackType_Inventory
            direct.append(copy)
            acquired.append(copy)
    notice = deposit_batch(pid, direct) if direct else []
    if notice is None:
        return pb.StatusCode_Item_Get_Fail
    if changed_slots:
        # Picking up loot only adds or increases stacks. Persist the final value
        # of each touched slot once, including repeated awards to the same stack.
        db.conn.executemany("INSERT OR REPLACE INTO private_temp_pack(player_id,slot,detail) VALUES(?,?,?)",
                            ((pid, index, held[index].SerializeToString()) for index in sorted(changed_slots)))
        notice.extend(held[index] for index in sorted(changed_slots))
    response_items.extend(acquired)
    if notice:
        if pack is None:
            publish(session, notice, limit=limit)
        else:
            pack.temp_pack_max_size = limit
            pack.items.extend(notice)
    return pb.StatusCode_OK


def store(session, req=None, rsp=None):
    pid = session.player_id
    db.reserve_inventory_write()
    held = slots(pid)
    received = deposit_batch(pid, held.values()) if held else []
    if received is None:
        return pb.StatusCode_Item_Get_Fail
    if rsp is not None:
        for item in held.values():
            acquired = rsp.items.add()
            acquired.CopyFrom(item)
            acquired.pack_type = pb.ItemDetail.PackType_Inventory
            acquired.main_item.ClearField("temp_pack_index")
    if held:
        replace_slots(pid,{})
    publish(session, received, clear=True)
    return pb.StatusCode_OK


def sort(session, req, rsp):
    held = slots(session.player_id)
    ordered = sorted(held.values(), key=lambda item: (
        item.main_item.item_id, item.main_item.temp_pack_index))
    if any(held.get(index) is not item or item.main_item.temp_pack_index != index
           for index, item in enumerate(ordered, 1)):
        held = compact(ordered)
        replace_slots(session.player_id, held)
    fill_pack(rsp.temp_pack, held, session.player_id)
    return pb.StatusCode_OK


def drop(session, req, rsp):
    held=slots(session.player_id)
    if held.pop(req.index,None) is None:
        fill_pack(rsp.temp_pack,held,session.player_id)
        return pb.StatusCode_BAD_REQ
    held=compact(held.values())
    replace_slots(session.player_id,held)
    fill_pack(rsp.temp_pack,held,session.player_id)
    return pb.StatusCode_OK


def wear(session, req, rsp):
    pid = session.player_id
    held = slots(pid)
    item = held.get(req.index)
    rows = db.get_characters(pid,req.char_id) if req.char_id else []
    if item is None or not rows:
        return pb.StatusCode_BAD_REQ
    char = pb.Character.FromString(rows[0])
    kind = item.main_item.WhichOneof("item")
    if kind not in ("weapon","armor") or not char.equipment_presets:
        return pb.StatusCode_BAD_REQ
    data = res.index(kind.title(), kind).get(item.main_item.item_id)
    actor = res.index("Character","character").get(req.char_id, {})
    if not data or data.get("new_weapon_system_type",0) != actor.get("new_weapon_system_type",0):
        return pb.StatusCode_BAD_REQ
    preset = next((p for p in char.equipment_presets if p.preset_index==char.in_use_equipment_preset_index),None)
    if preset is None:
        return pb.StatusCode_BAD_REQ
    instance = getattr(item.main_item,kind)
    if kind == "weapon":
        old, preset.weapon = preset.weapon, instance.instance_id
    else:
        part = next((a for a in preset.armors if a.equip_type == data.get("new_equip_type",0)),None)
        if part is None:
            return pb.StatusCode_BAD_REQ
        old,part.armor_id = part.armor_id,instance.instance_id
    changed = []
    if old:
        previous = db.get_item_detail(pid,instance_id=old)
        if not previous:
            return pb.StatusCode_BAD_REQ
        old_item = pb.ItemDetail.FromString(previous)
        if old_item.main_item.WhichOneof("item") != kind:
            return pb.StatusCode_BAD_REQ
        getattr(old_item.main_item,kind).wearer_id = 0
        db.set_item_detail(pid,old_item.SerializeToString(),instance_id=old)
        changed.append(old_item)
    instance.wearer_id=req.char_id
    changed.append(deposit(pid,item))
    db.set_character(pid,req.char_id,char.SerializeToString())
    del held[req.index]
    held=compact(held.values())
    replace_slots(pid,held)
    fill_pack(rsp.temp_pack,held,pid)
    publish(session,changed)
    from private_equipment_presets import sync_scene_equipment
    sync_scene_equipment(session, characters={req.char_id:char})
    return pb.StatusCode_OK


def page(session, req, rsp, kind, *, reader=None):
    start, end = req.start_index, req.end_index
    if end and start > end:
        return pb.StatusCode_BAD_REQ
    system = getattr(req, "weapon_system_type", 0)
    templates = None
    if system:
        templates = tuple(template for template, config in res.index(kind.title(), kind).items()
                          if config.get("new_weapon_system_type", 0) == system)
    if reader is None:
        result = inventory_index.page(db.conn, session.player_id, kind, templates, start, end)
    else:
        result = inventory_index.committed_page(reader, session.player_id, kind, templates, start, end)
        if result is None:
            return None
    return fill_page(rsp, kind, start, result)


def fill_page(rsp, kind, start, result):
    total, rows = result
    rsp.total_num = total
    rsp.end_index = min(start, total) + len(rows)
    entries = getattr(rsp, {"weapon": "weapons", "armor": "armors", "poster": "posters", "pet": "pets"}[kind])
    entries.extend(getattr(pb.ItemDetail.FromString(blob).main_item, kind) for blob, in rows)
    return pb.StatusCode_OK
