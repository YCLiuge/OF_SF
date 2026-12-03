from private_appearance import broadcast
from private_gameplay_transaction import run
from private_request import handler
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


def refresh_scene(session, char_id, star):
    team = session.scene_player.team
    changed = False
    for member in (team.char1, team.char2, team.char3):
        if member.char_id == char_id:
            member.char_star = star
            changed = True
    lead = getattr(session, "dungeon_lead", None)
    if lead is not None and lead.char_id == char_id:
        lead.char_star = star
    if changed:
        broadcast(session, pb.SceneActionType_UPDATE_EQUIP)


def settle(session, req, rsp, pending):
    player = session.player_id
    rows = db.get_characters(player, req.char_id)
    if not rows:
        return pb.StatusCode_CharNotExist
    character = pb.Character.FromString(rows[0])
    actor = res.index("Character", "character").get(req.char_id)
    config = res.index("Character", "character_star").get(req.char_id)
    if not actor or not config or not config.get("star_info"):
        return pb.StatusCode_CFG_NOT_FOUND
    stars = {row["star"]: row for row in config["star_info"]}
    last = max(stars)
    step = stars.get(character.star + 1) if character.star < last else stars[last]
    if not step or not step.get("item_i_d") or not step.get("item_num"):
        return pb.StatusCode_CFG_NOT_FOUND
    improved = character.star < last
    shard_id = step["item_i_d"]
    if improved:
        pending.balances.change(shard_id, -step["item_num"])
        character.star += 1
        db.set_character(player, req.char_id, character.SerializeToString())
        pending.after_commit.append((refresh_scene, (session, req.char_id, character.star)))
    if character.star >= last:
        raw = db.get_item_detail(player, shard_id)
        remaining = pending.balances.items.get(shard_id)
        if remaining is None and raw:
            remaining = pb.ItemDetail.FromString(raw)
        quantity = remaining.main_item.base_item.num if remaining else 0
        if quantity > 0:
            template = res.index("Item", "item").get(actor.get("item_i_d"), {})
            rule = f"Character_FullStarQuality{template.get('quality', 0)}_Exchange"
            config = res.index("GlobalConfig", "config", "key").get(rule)
            if not config or not config.get("values"):
                return pb.StatusCode_CFG_NOT_FOUND
            pending.balances.change(shard_id, -quantity)
            for entry in config["values"]:
                item, count = map(int, entry.split(":"))
                pending.grant({item: count * quantity}, rsp.items)
        elif not improved:
            return pb.StatusCode_ITEM_NOT_ENOUGH
    rsp.char_id, rsp.star = req.char_id, character.star
    return pb.StatusCode_OK


def star_up(session, req, rsp):
    return run(session, req, rsp, settle)


Handler = handler("CharacterStarUp", star_up, replay=True)
