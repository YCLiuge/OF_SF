"""Once-per-player private-realm balances and native inventory/collection unlocks."""
from collections import Counter
from dataclasses import dataclass
from types import MappingProxyType

from network.msg_id import MsgId
from private_furniture_catalog import MISSING_FURNITURE_MODELS
from proto import net_pb2 as pb
from utils.res_loader import res

INITIAL_BALANCE = 1_000_000
VERSION = "national-1.1.12-v1"
HEAD_VERSION = "national-1.1.12-heads-v1"
PHONE_VERSION = "national-1.1.12-phone-v1"
APPEARANCE_VERSION = "national-1.1.12-appearance-v1"
WARDROBE_VERSION = "national-1.1.12-wardrobe-v1"
TREE_VERSION = "national-1.1.12-tree-complete-v1"
RUN_VERSION = "national-1.1.12-tree-sprint-v1"
INVENTORY_VERSION = "national-1.1.12-inventory-recovery-v1"
FURNITURE_VERSION = "national-1.1.12-furniture-10000-v1"
CHAT_VERSION = "national-1.1.12-chat-expressions-v1"
FURNITURE_COPIES = 10_000
FURNITURE_UNLOCK = 100000040
# These Item rows have no wallpaper image in either November PC manifest.
MISSING_WALLPAPERS = {8055, 8058, 8200, 8305}
# The pinned November PC resources have no icon for these accessory rows.
MISSING_ACCESSORIES = {5180, *range(5439, 5471), 7136, 7137, *range(7253, 7261)}
# These authored umbrellas and tools have no prefab in the pinned PC package.
MISSING_UMBRELLAS = {
    *range(4027, 4030), *range(4068, 4080), 4108, 4109, *range(4156, 4170),
    *range(4205, 4220), *range(4276, 4280), *range(4325, 4330), *range(4360, 4380),
    *range(4412, 4420), *range(4460, 4470),
}
MISSING_TOOLS = {
    1001007, 1001008, *range(1002005, 1002010), *range(1003007, 1003010),
    *range(1004007, 1004010), *range(1005007, 1005010),
}
# The TapTap and Steam PC packages have no sprite for these hidden Chat rows.
# Only the two detective stickers have text in the original catalog.
CHAT_EMOTES_WITHOUT_SPRITES = {
    612031: None, 612032: None, 612033: None, 612034: None,
    622027: "[莫 | 真相大白]", 622028: "[莫 | 糟糕啦]",
    641027: None, 641028: None,
}
# Item bag tag 9 also includes stamina, progression counters, store products and
# physical-merchandise redemption markers. Only spendable currencies belong here.
CURRENCY_IDS = (
    101, 102, 103, 104, 105, 107, 108, 109, 110, 111, 112, 113, 114, 117, 119,
    120, 121, 122, 124, 125, 126, 131, 132, 133, 134,
    1600, 1601, 1602, 1603, 1604, 1605, 1606, 1607,
    6007, 6013, 6019, 6030, 6031, 6032, 6033, 6034, 6035, 6036, 6039, 6040, 6043, 6053,
)


def _rows(table, section):
    return res[table][section]["datas"]


@dataclass(frozen=True)
class Catalog:
    items: object
    fashion: frozenset
    furniture: frozenset
    animations: frozenset
    menu_actions: frozenset
    emoji: frozenset
    requirements: object
    emoji_requirements: object
    emoji_items: object
    head_stickers: object
    phone_items: object
    appearance_items: object
    appearance_tools: frozenset
    starter_teachable_actions: bool


def catalog(starter_teachable_actions=True):
    items = {row["i_d"]:row for row in _rows("Item","item")}
    achievements = {row["i_d"]:row for row in _rows("Achieve","achieve") if row.get("i_d")}
    animations = {row["i_d"] for row in _rows("Action","action_info") if row.get("anim_prefab")}
    furniture = {row["item_i_d"] for row in _rows("HomeItem","home_item")
                 if row.get("path") and row["item_i_d"] not in MISSING_FURNITURE_MODELS
                 and items.get(row["item_i_d"], {}).get("new_bag_item_tag") == pb.EBagItemTag_Furniture}
    fashion = {row["item_i_d"] for row in _rows("Fashion","fashion_info")
               if row.get("asset_full_name") and items.get(row.get("item_i_d"),{}).get("new_bag_item_tag")==pb.EBagItemTag_Fashion}
    amounts = dict.fromkeys(furniture, FURNITURE_COPIES) | dict.fromkeys(fashion, 1)
    actions = set()
    emoji = set()
    requirements = {}
    emoji_requirements = {}
    emoji_items = set()

    def collect_condition(row, tag, *, available_emoji=False):
        condition = row.get("achieve_condition_i_d")
        if not condition:
            return
        rule = achievements.get(condition,{})
        if (rule.get("new_achieve_condition")!=2 or rule.get("new_function_of_achievement")!=22
                or len(rule.get("param",()))!=1 or rule.get("count_param")!=1):
            return
        template = rule["param"][0]
        # Some visible chat icons have a condition but no corresponding inventory template.
        # Keep their native chat unlock without fabricating an item.
        requirements[condition] = rule["count_param"]
        if available_emoji:
            emoji_requirements[condition] = rule["count_param"]
        if items.get(template,{}).get("new_bag_item_tag")==tag:
            amounts[template] = 1
            if available_emoji:
                emoji_items.add(template)

    for entry in _rows("Expression","expression"):
        for group in entry["expression_group_info"]:
            clip = group.get("action_i_d")
            if clip not in animations:
                continue
            actions.add(entry["i_d"])
            if group.get("is_study") and not starter_teachable_actions:
                continue
            collect_condition(group,pb.EBagItemTag_Item)
            material = group.get("need_item_i_d")
            if material in items and group.get("need_item_count",0)>0:
                amounts[material] = max(amounts.get(material,0),group["need_item_count"])
    for entry in _rows("Chat","chat_emotion"):
        if entry.get("icon_i_d") or entry.get("icon_sketch_i_d"):
            emoji.add(entry["i_d"])
            collect_condition(entry, pb.EBagItemTag_Expression,
                              available_emoji=entry["i_d"] not in CHAT_EMOTES_WITHOUT_SPRITES)

    for coin in CURRENCY_IDS:
        if items[coin]["new_bag_item_tag"]!=pb.EBagItemTag_Currency:
            raise ValueError(f"Unsupported currency in resource set: {coin}")
        amounts[coin] = INITIAL_BALANCE
    head_ids = {entry["head_i_d"] for entry in _rows("Head","head")}
    if any(items.get(key,{}).get("new_bag_item_tag")!=pb.EBagItemTag_Head for key in head_ids):
        raise ValueError("The avatar directory contains an unknown sticker")
    templates = {}
    head_stickers = {}
    cases = res.index("Phone", "phone")
    phone_ids = {key for key, row in items.items()
                 if (row.get("new_bag_item_tag") == pb.EBagItemTag_WallPaper and key not in MISSING_WALLPAPERS)
                 or (row.get("new_bag_item_tag") == pb.EBagItemTag_PhoneCase and cases.get(key, {}).get("asset_path"))}
    phone_items = {}
    accessory_tags = {pb.EBagItemTag_Badge, pb.EBagItemTag_Pendant, pb.EBagItemTag_AvatarFrame}
    appearance_ids = {key for key, row in items.items() if row.get("new_bag_item_tag") in accessory_tags
                      and row.get("icon_i_d") and key not in MISSING_ACCESSORIES}
    appearance_ids.update(row["item_i_d"] for row in _rows("Umbrella", "umbrella")
                          if row.get("asset_full_name") and row.get("item_i_d") not in MISSING_UMBRELLAS
                          and items.get(row.get("item_i_d"), {}).get("new_bag_item_tag") == pb.EBagItemTag_Umbrella)
    from private_character_appearance import TOOLS
    appearance_tools = frozenset(row["i_d"] for row in _rows("Weapon", "weapon")
                                 if row.get("new_weapon_system_type") == 6 and row.get("new_weapon_type") in TOOLS.values()
                                 and row.get("item_i_d") == row["i_d"] and row.get("asset_full_name")
                                 and row["i_d"] not in MISSING_TOOLS
                                 and items.get(row["i_d"], {}).get("new_bag_item_tag") == pb.EBagItemTag_Weapon)
    appearance_items = {}
    for key,num in sorted((dict.fromkeys(head_ids | phone_ids | appearance_ids,1) | amounts).items()):
        row = items[key]
        detail = pb.ItemDetail(extra_quality=row.get("quality",0))
        info = detail.main_item
        info.item_id = key
        info.item_tag = row["new_bag_item_tag"]
        if info.item_tag==pb.EBagItemTag_Fashion:
            info.outfit.outfit_id = key
            info.outfit.dye_schemes.add().is_un_lock = True
        else:
            info.base_item.item_id = key
            info.base_item.num = num
        if key in head_ids:
            head_stickers[key] = detail.SerializeToString()
        elif key in phone_ids:
            phone_items[key] = detail.SerializeToString()
        elif key in appearance_ids:
            appearance_items[key] = detail.SerializeToString()
        else:
            templates[key] = detail.SerializeToString()
    return Catalog(MappingProxyType(templates),frozenset(fashion),frozenset(furniture),frozenset(animations),
                   frozenset(actions),frozenset(emoji),MappingProxyType(requirements),
                   MappingProxyType(emoji_requirements), MappingProxyType({key: templates[key] for key in emoji_items}),
                   MappingProxyType(head_stickers), MappingProxyType(phone_items), MappingProxyType(appearance_items), appearance_tools,
                   starter_teachable_actions)


def grant_collection(conn,player,version,templates):
    added=conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'private_entitlements',?)",
                       (player,version))
    if not added.rowcount:
        return False
    fill_collection(conn,player,templates)
    return True


def fill_collection(conn,player,templates):
    # A prior collection can contain extra copies, metadata or a sticker with zero stock.
    slots=",".join("?" for _ in templates)
    existing=dict(conn.execute(f"SELECT item_id,item_detail_blob FROM items WHERE player_id=? AND item_id IN ({slots})",
                               (player,*templates)))
    updates=[]
    for key,blob in templates.items():
        if key in existing:
            detail=pb.ItemDetail.FromString(existing[key])
            item=detail.main_item
            expected_tag=pb.ItemDetail.FromString(blob).main_item.item_tag
            if item.item_id!=key or item.item_tag!=expected_tag or not item.HasField("base_item"):
                raise ValueError(f"Invalid stored collection item {key}")
            if item.base_item.num>0:
                continue
            item.base_item.num=1
            blob=detail.SerializeToString()
        updates.append((player,key,blob))
    conn.executemany("INSERT INTO items(player_id,item_id,item_detail_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,item_id) DO UPDATE SET item_detail_blob=excluded.item_detail_blob",updates)


def grant_wardrobe(conn, player, definitions):
    added = conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'private_entitlements',?)",
                         (player, WARDROBE_VERSION))
    if not added.rowcount:
        return False
    slots = ",".join("?" for _ in definitions.fashion)
    owned = dict(conn.execute(f"SELECT item_id,item_detail_blob FROM items WHERE player_id=? AND item_id IN ({slots})",
                              (player, *definitions.fashion)))
    changes = []
    for key in definitions.fashion:
        raw = owned.get(key)
        if raw is None:
            changes.append((player, key, definitions.items[key]))
            continue
        detail = pb.ItemDetail.FromString(raw)
        item = detail.main_item
        if (item.item_tag == pb.EBagItemTag_Fashion and item.item_id == item.outfit.outfit_id == key
                and item.outfit.dye_schemes and item.outfit.dye_schemes[0].is_un_lock):
            continue
        item.item_tag = pb.EBagItemTag_Fashion
        item.item_id = item.outfit.outfit_id = key
        if not item.outfit.dye_schemes:
            item.outfit.dye_schemes.add()
        item.outfit.dye_schemes[0].is_un_lock = True
        changes.append((player, key, detail.SerializeToString()))
    conn.executemany("INSERT INTO items(player_id,item_id,item_detail_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,item_id) DO UPDATE SET item_detail_blob=excluded.item_detail_blob", changes)
    return True


def _furniture_stock(conn, player, definitions):
    upgrade = conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) "
                           "VALUES(?,'private_entitlements',?)", (player, FURNITURE_VERSION)).rowcount
    furniture = definitions.furniture
    # After migration only absent rows need recovery. A recorded zero is a valid balance.
    stored = dict(conn.execute("SELECT item_id,CASE WHEN ? THEN item_detail_blob END FROM items "
                               "WHERE player_id=? AND item_id BETWEEN ? AND ?",
                               (upgrade, player, min(furniture), max(furniture))))
    wanted = furniture if upgrade else furniture - stored.keys()
    if not wanted:
        return {}
    occupied = Counter(pb.FurnitureDetailsInfo.FromString(raw).furniture_item_id for raw, in conn.execute(
        "SELECT furniture_detail_blob FROM furnitures WHERE player_id=? AND scene_id=9999", (player,)))
    occupied.update(row[0] for row in conn.execute("SELECT item FROM realm_hand_furniture WHERE player=?", (player,)))
    rows = {}
    for key in wanted:
        target = max(0, FURNITURE_COPIES - occupied[key])
        raw = stored.get(key)
        if raw is None and target == FURNITURE_COPIES:
            rows[key] = definitions.items[key]
            continue
        detail = pb.ItemDetail.FromString(raw if raw is not None else definitions.items[key])
        info = detail.main_item
        balance = info.base_item.num
        valid = (info.item_id == info.base_item.item_id == key and info.item_tag == pb.EBagItemTag_Furniture)
        if not valid:
            detail.ParseFromString(definitions.items[key])
        elif raw is not None and balance >= target:
            continue
        detail.main_item.base_item.num = max(target, balance) if raw is not None else target
        rows[key] = detail.SerializeToString()
    return rows


def repair_inventory(conn, player, definitions):
    """Recover missing starter rows without resetting spent stocks or duplicating reserved furniture."""
    first = conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) "
                         "VALUES(?,'private_entitlements',?)", (player, INVENTORY_VERSION)).rowcount
    rows = _furniture_stock(conn, player, definitions)
    if first:
        owned = {row[0] for row in conn.execute("SELECT item_id FROM items WHERE player_id=?", (player,))}
        items = res.index("Item", "item")
        for key in CURRENCY_IDS:
            if key not in owned:
                rows[key] = definitions.items[key]
        # A claimed welcome letter is a durable receipt for its consumables. Keep a
        # stored zero, dye choice or higher balance, and never claim unread mail here.
        for raw, in conn.execute("SELECT mail_blob FROM mail WHERE player_id=?", (player,)):
            letter = pb.MailBriefData.FromString(raw)
            if (letter.mail_state != pb.MailState_CLAIMED or letter.sender != "区服公告"
                    or letter.title != "公益公告"):
                continue
            for item in letter.items:
                cfg = items.get(item.item_id, {})
                if item.item_id in owned or item.item_id in rows or not item.num or cfg.get("new_u_i_tag") != 1:
                    continue
                detail = pb.ItemDetail(extra_quality=cfg.get("quality", 0))
                info = detail.main_item
                info.item_id = info.base_item.item_id = item.item_id
                info.item_tag = cfg["new_bag_item_tag"]
                info.base_item.num = item.num
                rows[item.item_id] = detail.SerializeToString()
    conn.executemany("INSERT INTO items(player_id,item_id,item_detail_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,item_id) DO UPDATE SET item_detail_blob=excluded.item_detail_blob",
                     ((player, key, value) for key, value in rows.items()))
    return bool(rows)


def _achievement_rows(conn, player, requirements):
    conditions = tuple(requirements)
    for offset in range(0, len(conditions), 500):
        keys = conditions[offset:offset + 500]
        marks = ",".join("?" for _ in keys)
        yield from conn.execute(
            f"SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=? AND achieve_id IN ({marks})",
            (player, *keys))


def _grant_achievement_counts(conn, player, requirements):
    prior_counts = dict(_achievement_rows(conn, player, requirements))
    changes = []
    for condition, minimum in requirements.items():
        raw = prior_counts.get(condition)
        entry = pb.Achieve.FromString(raw) if raw else pb.Achieve(achieve_id=condition)
        if entry.count < minimum:
            entry.count = minimum
            changes.append((player, condition, entry.SerializeToString()))
    conn.executemany("INSERT INTO achieve(player_id,achieve_id,achieve_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,achieve_id) DO UPDATE SET achieve_blob=excluded.achieve_blob", changes)


def grant(conn, player, definitions):
    """The caller owns the SQLite transaction. The receipt and every grant commit together."""
    new_heads=grant_collection(conn,player,HEAD_VERSION,definitions.head_stickers)
    wardrobe = grant_wardrobe(conn, player, definitions)
    new_phone=grant_collection(conn,player,PHONE_VERSION,definitions.phone_items)
    new_appearance = grant_collection(conn, player, APPEARANCE_VERSION, definitions.appearance_items)
    if new_appearance:
        grant_weapon_templates(conn, player, definitions.appearance_tools)
    tree = conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'private_entitlements',?)",
                        (player, TREE_VERSION)).rowcount
    if tree:
        from private_badge_tree import unlock_all
        unlock_all(conn, player)
    run_unlock = conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) "
                              "VALUES(?,'private_entitlements',?)", (player, RUN_VERSION)).rowcount
    if run_unlock and not tree:
        from private_badge_tree import repair_run_unlock
        repair_run_unlock(conn, player)
    acquired=conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?, 'private_entitlements', ?)",
                          (player,VERSION))
    if not acquired.rowcount:
        new_chat = grant_collection(conn, player, CHAT_VERSION, definitions.emoji_items)
        if new_chat:
            _grant_achievement_counts(conn, player, definitions.emoji_requirements)
        repaired = repair_inventory(conn, player, definitions)
        return bool(new_heads or wardrobe or new_phone or new_appearance or tree or run_unlock or new_chat or repaired)
    starter_key = "study-all-v1" if definitions.starter_teachable_actions else "study-manual-v1"
    conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'private_entitlements',?)",(player,starter_key))
    existing = dict(conn.execute("SELECT item_id,item_detail_blob FROM items WHERE player_id=?",(player,)))
    changes = []
    for key,template in definitions.items.items():
        if key in definitions.fashion or key in definitions.furniture:
            continue  # These collections have their own stock and ownership rules.
        prior = existing.get(key)
        if prior is None:
            changes.append((player,key,template))
            continue
        detail = pb.ItemDetail.FromString(prior)
        info = detail.main_item
        if info.item_id != key:
            raise ValueError(f"Inventory key and native item differ for item {key}")
        if info.HasField("outfit"):
            continue  # Preserve presets and owned dye schemes verbatim.
        if not info.HasField("base_item"):
            raise ValueError(f"Unexpected inventory representation for item {key}")
        target = INITIAL_BALANCE if key in CURRENCY_IDS else max(info.base_item.num,1)
        if info.base_item.num != target:
            info.base_item.num = target
            changes.append((player,key,detail.SerializeToString()))
    conn.executemany("INSERT INTO items(player_id,item_id,item_detail_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,item_id) DO UPDATE SET item_detail_blob=excluded.item_detail_blob",changes)

    _grant_achievement_counts(conn, player, definitions.requirements)
    conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) "
                 "VALUES(?,'private_entitlements',?)", (player, CHAT_VERSION))
    repair_inventory(conn, player, definitions)
    return True


def migrate(conn, definitions):
    versions = (VERSION, HEAD_VERSION, PHONE_VERSION, APPEARANCE_VERSION, TREE_VERSION, WARDROBE_VERSION,
                INVENTORY_VERSION, FURNITURE_VERSION, RUN_VERSION, CHAT_VERSION)
    marks = ",".join("?" for _ in versions)
    players = conn.execute(f"""SELECT p.player_id FROM players AS p WHERE
        (SELECT count(*) FROM claimed_rewards AS c WHERE c.player_id=p.player_id
         AND c.system='private_entitlements' AND c.key IN ({marks})) < ?""", (*versions, len(versions))).fetchall()
    for player, in players:
        with conn:
            grant(conn,player,definitions)


def publish_furniture_unlock(session):
    if getattr(session, "furniture_unlock_pending", False):
        from private_request import set_after_commit
        session.send(MsgId.PlayerUnlockFunctionNotice, pb.PlayerUnlockFunctionNotice(
            status=pb.StatusCode_OK, unlock_functions=[FURNITURE_UNLOCK]), 0)
        set_after_commit(session, "furniture_unlock_pending", False)


def notify(session):
    actions = pb.AchieveActionUnLockNotice(status=pb.StatusCode_OK)
    from private_actions_study import unlocks
    unlocks(session,actions)
    session.send(MsgId.AchieveActionUnLockNotice,actions,0)
    notify_chat_emotes(session)


def notify_chat_emotes(session):
    from utils import db

    data = session.entitlements
    progress = pb.AchieveNotice(status=pb.StatusCode_OK)
    for condition, raw in _achievement_rows(db.conn, session.player_id, data.emoji_requirements):
        entry = pb.Achieve.FromString(raw)
        if entry.count >= data.emoji_requirements[condition]:
            progress.achieves.append(entry)
    if progress.achieves:
        session.send(MsgId.AchieveNotice, progress, 0)
    emoji = pb.ChatUnLockExpressionNotice(status=pb.StatusCode_OK)
    emoji.expression_id.extend(sorted(data.emoji.difference(CHAT_EMOTES_WITHOUT_SPRITES)))
    session.send(MsgId.ChatUnLockExpressionNotice,emoji,0)


def playable_characters():
    return {key for key, row in res.index("Character", "character").items()
            if row.get("item_i_d") == key and row.get("asset_full_name")
            and row.get("spell_i_ds") and row.get("default_weapon_i_d")}


def equipable_weapons():
    items = res.index("Item", "item")
    return {key for key, row in res.index("Weapon", "weapon").items()
            if row.get("item_i_d") == key and row.get("asset_full_name") and key not in MISSING_TOOLS
            and items.get(key, {}).get("new_bag_item_tag") == pb.EBagItemTag_Weapon}


def grant_new_roster(player):
    """Grant a new private role its playable national roster and equipable weapon templates."""
    from utils import db
    from utils.pb_create import make_item
    from private_field_gathering import upgrade_tools

    owned_characters = {row[0] for row in db.conn.execute(
        "SELECT character_id FROM characters WHERE player_id=?", (player,))}
    characters = [db.add_character(player, key) for key in sorted(playable_characters() - owned_characters)]
    upgrade_tools(player, characters)
    grant_weapon_templates(db.conn, player, equipable_weapons())
    config = res.index("GlobalConfig", "config", "key")
    for key in ("UnLockHomeSet1_Item", "UnLockHomeSet2_Item", "UnLockHomeSet3_Item"):
        template = int(config[key]["values"][0])
        if not db.get_item_detail(player, template):
            db.set_item_detail(player, make_item(template, 1, player).SerializeToString(), template)


def restore_unfinished_roster(player):
    """Backfill the seven restored roles on first login, including previously imported saves."""
    from hidden_characters import ROLES
    from private_character_training import apply_skill_ranks
    from private_field_gathering import upgrade_tools
    from utils import db
    from utils.pb_create import make_item

    if not db.conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) "
                           "VALUES(?,'private_entitlements','restored-roster-v1')", (player,)).rowcount:
        return
    db.conn.execute("""INSERT INTO instance(player_id,instance_id)
        SELECT ?,coalesce(max(instance_id),0) FROM items_s WHERE player_id=?
        ON CONFLICT(player_id) DO UPDATE SET instance_id=max(instance_id,excluded.instance_id)""", (player, player))
    added = []
    for key in ROLES:
        existing = db.get_characters(player, key)
        if not existing:
            added.append(db.add_character(player, key))
            continue
        # Some imported builds already let the player own the role. Preserve
        # their levels, chosen equipment, dyes and presets, filling only holes.
        actor = pb.Character.FromString(existing[0])
        cfg = res.index("Character", "character")[key]
        # Early builds saved hidden-role progress by position before the spell
        # IDs were known. Recover those ranks before normalizing by ID.
        known = {slot.skill_id for slot in actor.character_skill_list}
        authored = (*cfg["spell_i_ds"][:2], cfg["ex_spell_i_ds"][0])
        for slot, spell in zip(actor.character_skill_list, authored):
            if not slot.skill_id and spell not in known:
                slot.skill_id = spell
                known.add(spell)
        apply_skill_ranks(actor, cfg)
        if not actor.equipment_presets:
            actor.equipment_presets.add(preset_index=0)
        if not actor.equipment_presets[0].weapon:
            item = make_item(cfg["default_weapon_i_d"], 1, player, equipment_level=1)
            weapon = item.main_item.weapon
            weapon.wearer_id = key
            db.set_item_detail(player, item.SerializeToString(), instance_id=weapon.instance_id)
            actor.equipment_presets[0].weapon = weapon.instance_id
        if not actor.outfit_presets:
            for ix in range(3):
                actor.outfit_presets.add(preset_index=ix)
        for preset in actor.outfit_presets:
            if not preset.clothes:
                preset.clothes = cfg["cloth_i_d"]
            if not preset.hair:
                preset.hair = cfg["hair_i_d"]
        blob = actor.SerializeToString()
        if blob != existing[0]:
            db.set_character(player, key, blob)
    upgrade_tools(player, added)


def grant_weapon_templates(conn, player, templates):
    from private_collection_queries import remember_item
    from private_field_gathering import restore_legacy_rod_wear
    from utils.pb_create import make_item

    wanted = set(templates)
    for raw, in conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=?", (player,)):
        item = pb.ItemDetail.FromString(raw).main_item
        if item.HasField("weapon"):
            wanted.discard(item.weapon.weapon_id)
    if not wanted:
        return
    largest, = conn.execute("SELECT COALESCE(MAX(instance_id),0) FROM items_s WHERE player_id=?", (player,)).fetchone()
    for template in sorted(wanted):
        detail = make_item(template, 1, player, connection=conn, minimum_instance_id=largest+1)
        restore_legacy_rod_wear(conn, player, detail.main_item.weapon)
        raw = detail.SerializeToString()
        conn.execute("INSERT INTO items_s(player_id,instance_id,item_detail_blob) VALUES(?,?,?)",
                     (player, detail.main_item.weapon.instance_id, raw))
        remember_item(player, raw, connection=conn)
