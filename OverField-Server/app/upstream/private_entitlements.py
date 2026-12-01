"""Once-per-player private-realm balances and native inventory/collection unlocks."""
from dataclasses import dataclass
from types import MappingProxyType

from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res

INITIAL_BALANCE = 1_000_000
VERSION = "national-1.1.12-v1"
HEAD_VERSION = "national-1.1.12-heads-v1"
PHONE_VERSION = "national-1.1.12-phone-v1"
FURNITURE_UNLOCK = 100000040
# These Item rows have no wallpaper image in either November PC manifest.
MISSING_WALLPAPERS = {8055, 8058, 8200, 8305}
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
    furniture: frozenset
    animations: frozenset
    menu_actions: frozenset
    emoji: frozenset
    requirements: object
    head_stickers: object
    phone_items: object
    starter_teachable_actions: bool


def catalog(starter_teachable_actions=True):
    items = {row["i_d"]:row for row in _rows("Item","item")}
    achievements = {row["i_d"]:row for row in _rows("Achieve","achieve") if row.get("i_d")}
    animations = {row["i_d"] for row in _rows("Action","action_info") if row.get("anim_prefab")}
    furniture = {row["item_i_d"] for row in _rows("HomeItem","home_item")
                 if row.get("path") and items.get(row.get("item_i_d"),{}).get("new_bag_item_tag")==pb.EBagItemTag_Furniture}
    fashion = {row["item_i_d"] for row in _rows("Fashion","fashion_info")
               if row.get("asset_full_name") and items.get(row.get("item_i_d"),{}).get("new_bag_item_tag")==pb.EBagItemTag_Fashion}
    amounts = {item:1 for item in furniture | fashion}
    actions = set()
    emoji = set()
    requirements = {}

    def collect_condition(row, tag):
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
        if items.get(template,{}).get("new_bag_item_tag")==tag:
            amounts[template] = 1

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
            collect_condition(entry,pb.EBagItemTag_Expression)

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
    for key,num in sorted((dict.fromkeys(head_ids | phone_ids,1) | amounts).items()):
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
        else:
            templates[key] = detail.SerializeToString()
    return Catalog(MappingProxyType(templates),frozenset(furniture),frozenset(animations),
                   frozenset(actions),frozenset(emoji),MappingProxyType(requirements),MappingProxyType(head_stickers),
                   MappingProxyType(phone_items), starter_teachable_actions)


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


def grant(conn, player, definitions):
    """The caller owns the SQLite transaction. The receipt and every grant commit together."""
    new_heads=grant_collection(conn,player,HEAD_VERSION,definitions.head_stickers)
    new_phone=grant_collection(conn,player,PHONE_VERSION,definitions.phone_items)
    acquired=conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?, 'private_entitlements', ?)",
                          (player,VERSION))
    if not acquired.rowcount:
        return new_heads or new_phone
    starter_key = "study-all-v1" if definitions.starter_teachable_actions else "study-manual-v1"
    conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'private_entitlements',?)",(player,starter_key))
    placed = {pb.FurnitureDetailsInfo.FromString(raw).furniture_item_id for raw, in conn.execute(
        "SELECT furniture_detail_blob FROM furnitures WHERE player_id=?",(player,))}
    placed.update(row[0] for row in conn.execute("SELECT item FROM realm_hand_furniture WHERE player=?",(player,)))
    existing = dict(conn.execute("SELECT item_id,item_detail_blob FROM items WHERE player_id=?",(player,)))
    changes = []
    for key,template in definitions.items.items():
        prior = existing.get(key)
        if key in placed:
            continue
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

    prior_counts = {}
    conditions = tuple(definitions.requirements)
    for offset in range(0, len(conditions), 500):
        keys = conditions[offset:offset+500]
        marks = ",".join("?" for _ in keys)
        prior_counts.update(conn.execute(
            f"SELECT achieve_id,achieve_blob FROM achieve WHERE player_id=? AND achieve_id IN ({marks})",
            (player, *keys)))
    changes = []
    for condition,minimum in definitions.requirements.items():
        raw = prior_counts.get(condition)
        entry = pb.Achieve.FromString(raw) if raw else pb.Achieve(achieve_id=condition)
        if entry.count<minimum:
            entry.count=minimum
            changes.append((player,condition,entry.SerializeToString()))
    conn.executemany("INSERT INTO achieve(player_id,achieve_id,achieve_blob) VALUES(?,?,?) "
                     "ON CONFLICT(player_id,achieve_id) DO UPDATE SET achieve_blob=excluded.achieve_blob",changes)
    return True


def migrate(conn, definitions):
    players=conn.execute("""SELECT p.player_id FROM players p WHERE
            NOT EXISTS (SELECT 1 FROM claimed_rewards c WHERE c.player_id=p.player_id AND c.system='private_entitlements' AND c.key=?)
            OR NOT EXISTS (SELECT 1 FROM claimed_rewards c WHERE c.player_id=p.player_id AND c.system='private_entitlements' AND c.key=?)
            OR NOT EXISTS (SELECT 1 FROM claimed_rewards c WHERE c.player_id=p.player_id AND c.system='private_entitlements' AND c.key=?)""",
            (VERSION,HEAD_VERSION,PHONE_VERSION)).fetchall()
    for player, in players:
        with conn:
            grant(conn,player,definitions)


def notify(session):
    data = session.entitlements
    actions = pb.AchieveActionUnLockNotice(status=pb.StatusCode_OK)
    from private_actions_study import unlocks
    unlocks(session,actions)
    session.send(MsgId.AchieveActionUnLockNotice,actions,0)
    emoji = pb.ChatUnLockExpressionNotice(status=pb.StatusCode_OK)
    emoji.expression_id.extend(sorted(data.emoji.difference(CHAT_EMOTES_WITHOUT_SPRITES)))
    session.send(MsgId.ChatUnLockExpressionNotice,emoji,0)


def grant_new_roster(player):
    """Grant a new private role its playable national roster and equipable weapon templates."""
    from utils import db
    from utils.pb_create import make_item
    from private_field_gathering import upgrade_tools

    owned_characters = {row[0] for row in db.conn.execute(
        "SELECT character_id FROM characters WHERE player_id=?", (player,))}
    characters = []
    for row in _rows("Character", "character"):
        key = row["i_d"]
        if (key not in owned_characters and row.get("asset_full_name") and row.get("spell_i_ds")
                and row.get("default_weapon_i_d") and row.get("item_i_d") == key):
            characters.append(db.add_character(player, key))
    upgrade_tools(player, characters)
    owned_weapons = set()
    for raw, in db.conn.execute("SELECT item_detail_blob FROM items_s WHERE player_id=?", (player,)):
        item = pb.ItemDetail.FromString(raw).main_item
        if item.HasField("weapon"):
            owned_weapons.add(item.weapon.weapon_id)
    items = res.index("Item", "item")
    for weapon in _rows("Weapon", "weapon"):
        key = weapon["i_d"]
        if (key in owned_weapons or weapon.get("item_i_d") != key or not weapon.get("asset_full_name")
                or items.get(key, {}).get("new_bag_item_tag") != pb.EBagItemTag_Weapon):
            continue
        item = make_item(key, 1, player)
        db.set_item_detail(player, item.SerializeToString(), instance_id=item.main_item.weapon.instance_id)
    config = res.index("GlobalConfig", "config", "key")
    for key in ("UnLockHomeSet1_Item", "UnLockHomeSet2_Item", "UnLockHomeSet3_Item"):
        template = int(config[key]["values"][0])
        if not db.get_item_detail(player, template):
            db.set_item_detail(player, make_item(template, 1, player).SerializeToString(), template)
