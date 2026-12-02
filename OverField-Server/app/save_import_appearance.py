"""Restore explicit worn selections from owned items and realm-issued tools."""
from private_appearance import owned
from private_character_appearance import TOOLS
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


PROFILE = {"avatar_frame": pb.EBagItemTag_AvatarFrame, "pendant": pb.EBagItemTag_Pendant,
           "phone_background": pb.EBagItemTag_WallPaper, "phone_case": pb.EBagItemTag_PhoneCase}
ACTOR = {"badge": pb.EBagItemTag_Badge, "umbrella_id": pb.EBagItemTag_Umbrella}


def validate(data, actors, gear_index, gear, entitlements):
    from save_import_gameplay import number, numbers, row, rows

    if type(data) is not dict or set(data) != {"profile", "actors"}:
        raise ValueError("invalid appearance")
    items = res.index("Item", "item")
    weapons = res.index("Weapon", "weapon")

    def validate_selections(values, tags):
        if type(values) is not dict or values.keys() - tags.keys():
            raise ValueError("invalid appearance selection")
        result = {}
        for field,key in values.items():
            number(key, 0xffffffff)
            if field == "phone_case" and not key:
                key = 7000
            if not key or (field == "badge" and key == 5000) or items.get(key, {}).get("new_bag_item_tag") == tags[field]:
                if field == "phone_background" and not key:
                    continue
                if entitlements and field.startswith("phone_") and key not in entitlements.phone_items:
                    continue
                result[field] = key
        return result

    profile = validate_selections(data["profile"], PROFILE)
    seen = set()
    selections = []
    for entry in rows(data["actors"], len(res.index("Character", "character"))):
        actor,selected,tools = row(entry, 3)
        number(actor)
        if actor in seen or type(tools) is not dict or tools.keys() - TOOLS.keys():
            raise ValueError("invalid character appearance")
        seen.add(actor)
        selected = validate_selections(selected, ACTOR)
        cleaned = {}
        for field, reference in tools.items():
            template, index = numbers(reference, 2)
            if not template and not index:
                cleaned[field] = [0, 0]
                continue
            config = weapons.get(template, {})
            if config.get("new_weapon_type") != TOOLS[field] or config.get("new_weapon_system_type") != 6:
                continue
            if index and (index > len(gear) or gear[index - 1][:2] != [1, template]):
                continue
            mapped = gear_index.get(index, 0)
            if mapped or (entitlements and template in entitlements.appearance_tools):
                cleaned[field] = [template, mapped]
        if actor in actors and (selected or cleaned):
            selections.append([actor, selected, cleaned])
    return {"profile": profile, "actors": selections}


def restore(player, data, instances):
    for field, key in data["profile"].items():
        if key and not owned(player, key, PROFILE[field]):
            continue
        if field == "phone_case":
            db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'player','phone_case',?)", (player, key))
        else:
            db.set_players_info(player, field, key)

    available = {}
    if any(template and not index for _,_,tools in data["actors"] for template,index in tools.values()):
        for raw, in db.conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=? ORDER BY instance_id", (player,)):
            item = pb.ItemDetail.FromString(raw).main_item
            if item.HasField("weapon"):
                available.setdefault(item.weapon.weapon_id, item.weapon.instance_id)
    leader, = db.get_players_info(player, "character_id")
    for actor,selected,tools in data["actors"]:
        char = pb.Character.FromString(db.get_characters(player, actor)[0])
        appearance = char.character_appearance
        for field,key in selected.items():
            if not key or (field == "badge" and key == 5000) or owned(player, key, ACTOR[field]):
                setattr(appearance, field, key)
        for field,(template,index) in tools.items():
            iid = instances[index - 1] if index else available.get(template, 0)
            if iid or not template:
                setattr(appearance, field, iid)
        if actor == leader and "badge" in selected:
            db.set_players_info(player, "team_leader_badge", appearance.badge)
        db.set_character(player, actor, char.SerializeToString())
