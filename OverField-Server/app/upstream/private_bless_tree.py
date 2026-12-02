"""National 1.1.12 blessing-tree layouts, private balances and per-character redemptions."""
from collections import Counter
import json

from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
import private_shop as shop
from private_shop import now
from realm_blessings import cycle_number, edition_window
from utils import db


def layout(tree):
    row = res.index("BlessingTree", "blessing_tree_info").get(tree, {})
    return {node["box_i_d"]: node for node in row.get("blessing_tree_info_group_info", ())}


def known_nodes(stored, nodes):
    # Earlier servers accidentally appended any requested box, including unknown IDs.
    return list(dict.fromkeys(node for node in stored if node in nodes))


def overrides():
    from private_events import _decoded, raw_settings

    return {row["id"]:row for row in _decoded(raw_settings()).get("blessings", ())}


def period_for(layout_id, custom, cycle):
    edition = res.index("BlessingTree", "blessing_tree", "blessing_tree_info_i_d").get(layout_id)
    if edition is None:
        return (), 0
    key = edition["i_d"]
    return edition_window(key, custom.get(key), cycle)


def claims_for(player, tree, cycle):
    if not cycle:
        return db.get_bless_tree(player, tree)
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='blessing_cycle' AND k=?",
                          (player, f"{cycle}:{tree}")).fetchone()
    return json.loads(row[0]) if row else ()


def save_claims(player, tree, cycle, claims):
    if not cycle:
        db.set_bless_tree(player, tree, claims)
        return
    db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'blessing_cycle',?,?)",
                    (player, f"{cycle}:{tree}", json.dumps(claims)))


def query(session, req, rsp):
    rsp.def_id = req.def_id
    nodes = layout(req.def_id)
    if not nodes:
        return pb.StatusCode_CFG_NOT_FOUND
    _, cycle = period_for(req.def_id, overrides(), cycle_number(now()))
    rsp.tress.SetInParent()
    rsp.tress.tree_ids.extend(known_nodes(claims_for(session.player_id, req.def_id, cycle), nodes))
    return pb.StatusCode_OK


def restore_legacy_items(player, earned):
    # The old redemption handler activated the base_item oneof on equipment and outfits
    # and stored them under a template ID. Recover only rows with this specific signature.
    for template, confirmed in earned.items():
        stock = shop.balance(player, template)
        if not stock:
            continue
        info = stock.main_item
        if (info.item_id != template or info.WhichOneof("item") != "base_item"
                or info.base_item.item_id != 0 or not 1 <= info.base_item.num <= confirmed):
            continue
        db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (player, template))
        shop.award(player, {template:info.base_item.num}, pb.ShopBuyRsp(), pb.PackNotice())


def login_notice(player):
    notice = pb.BlessTreeNotice(status=pb.StatusCode_OK)
    stored = db.get_bless_tree(player)
    catalog = res.index("Item", "item")
    typed = shop.INSTANCE_TAGS | {pb.EBagItemTag_Fashion}
    custom = overrides()
    cycle = cycle_number(now())
    repeated = {}
    if cycle:
        prefix = f"{cycle}:"
        for key, raw in db.conn.execute("SELECT k,v FROM player_kv WHERE player_id=? AND ns='blessing_cycle' AND k LIKE ?",
                                       (player, prefix + "%")):
            repeated[int(key[len(prefix):])] = json.loads(raw)
    earned = Counter()
    for tree in res.index("BlessingTree", "blessing_tree_info"):
        nodes = layout(tree)
        claims = known_nodes(stored.get(tree, ()), nodes)
        _, selected = period_for(tree, custom, cycle)
        visible = known_nodes(repeated.get(tree, ()), nodes) if selected else claims
        notice.trees[tree].tree_ids.extend(visible)
        for key in claims:
            row = nodes[key]
            template = row["reward_item_i_d"]
            if catalog[template]["new_bag_item_tag"] in typed:
                earned[template] += row["reward_item_count"]
    restore_legacy_items(player, earned)
    return notice


def unlock(session, req, rsp):
    rsp.def_id, rsp.tree_id = req.def_id, req.tree_id
    player = session.player_id
    nodes = layout(req.def_id)
    node = nodes.get(req.tree_id)
    if not node:
        return pb.StatusCode_CFG_NOT_FOUND
    instant = now()
    window, cycle = period_for(req.def_id, overrides(), cycle_number(instant))
    got = known_nodes(claims_for(player, req.def_id, cycle), nodes)
    if req.tree_id in got:
        return pb.StatusCode_PLAYER_BLESS_TREE_EXIST
    if not window or not window[0] <= instant.strftime("%Y-%m-%d %H:%M:%S") <= window[1]:
        return pb.StatusCode_Activity_Close
    parent = node.get("relate_box_i_d")
    if parent and parent not in got:
        return pb.StatusCode_PLAYER_BLESS_NEED_NODE
    currency, amount = node["item_i_d"], node["item_count"]
    stock = shop.balance(player, currency)
    if not stock or stock.main_item.WhichOneof("item") != "base_item" or stock.main_item.base_item.num < amount:
        return pb.StatusCode_ITEM_NOT_ENOUGH
    # Use the shared typed grant path so fashion keeps its dye presets and equipment has an instance ID.
    notice = pb.PackNotice(status=pb.StatusCode_OK)
    grant = pb.ShopBuyRsp()
    if not db.conn.in_transaction:
        db.conn.execute("BEGIN")
    db.conn.execute("SAVEPOINT bless_tree_node")
    try:
        stock.main_item.base_item.num -= amount
        db.set_item_detail(player, stock.SerializeToString(), currency)
        shop.award(player, {node["reward_item_i_d"]:node["reward_item_count"]}, grant, notice)
        save_claims(player, req.def_id, cycle, got + [req.tree_id])
    except (shop.UnsupportedGoods, OverflowError):
        db.conn.execute("ROLLBACK TO bless_tree_node")
        return pb.StatusCode_CFG_NOT_FOUND
    except BaseException:
        db.conn.execute("ROLLBACK TO bless_tree_node")
        raise
    finally:
        db.conn.execute("RELEASE bless_tree_node")
    if node["reward_item_i_d"] != currency:
        notice.items.add().CopyFrom(stock)
    rsp.rewards.extend(grant.items)
    session.send(MsgId.PackNotice, notice, 0)
    return pb.StatusCode_OK
