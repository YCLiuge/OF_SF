"""Complete permanent profile gates inside the full-save redemption transaction."""
from handlers.Tutorial import EVENTS, completed_phases
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res
from private_all_items import grant_missing_roster
from private_bottle_intro import PLAZA, SCENE, departed, is_enrolled
from private_dungeons import credit_player_experience
from private_entitlements import playable_characters
import private_world_levels as world_levels


def _complete_levels(player, pending):
    level, selected, highest = world_levels.state(player)
    levels = res.index("Level", "player_level")
    maximum_level = max(levels)
    if level < maximum_level:
        if level not in levels:
            level = min(levels)
            db.conn.execute("UPDATE players SET level=? WHERE player_id=?", (level, player))
        # Keep accumulated EXP, including any excess in an imported save.
        required = sum(row["need_exp"] for key, row in levels.items() if level <= key < maximum_level)
        pending.notices.append((MsgId.PlayerLevelExpNotice, credit_player_experience(player, required)))
    maximum = max(world_levels.tiers())
    if highest < maximum:
        world_levels.select_level(db.conn, player, selected, unlocked=maximum)


def _complete_functions(player, pending):
    functions = res.index("PlayerUnlock", "player_unlock")
    current = list(db.get_players_info(player, "unlock_functions")[0] or ())
    added = sorted(functions.keys() - set(current))
    if added:
        db.set_players_info(player, "unlock_functions", current + added)
        pending.notices.append((MsgId.PlayerUnlockFunctionNotice, pb.PlayerUnlockFunctionNotice(
            status=pb.StatusCode_OK, unlock_functions=added)))

    # The journal and other UI entry points also test possession of an unlock item.
    # One PlayerUnlock row refers to a currency; its balance is independent of the gate.
    items = res.index("Item", "item")
    keys = {row["item_i_d"] for row in functions.values()
            if items[row["item_i_d"]]["new_bag_item_tag"] == pb.EBagItemTag_UnlockItem}
    config = res.index("GlobalConfig", "config", "key")
    keys.update(int(config[f"UnLockHomeSet{n}_Item"]["values"][0]) for n in (1, 2, 3))
    placeholders = ",".join("?" for _ in keys)
    held = db.conn.execute(f"SELECT item_id,item_detail_blob FROM items WHERE player_id=? "
                           f"AND item_id IN ({placeholders})", (player, *keys))
    present = {key for key, raw in held if pb.ItemDetail.FromString(raw).main_item.base_item.num > 0}
    for key in sorted(keys - present):
        pending.balances.change(key, 1)


def complete_profile(session, pending):
    player = session.player_id
    _complete_levels(player, pending)
    _complete_functions(player, pending)
    grant_missing_roster(player, playable_characters(), pending.pack, pending.balances)
    seen = completed_phases(player) | EVENTS.keys()
    db.conn.executemany("""INSERT INTO player_kv VALUES(?,'tutorial',?,1)
        ON CONFLICT(player_id,ns,k) DO UPDATE SET v=1 WHERE cast(v AS INTEGER)<1""",
        ((player, str(phase)) for phase in EVENTS))
    encoded = ",".join(map(str, sorted(seen))).encode("ascii")
    db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'tutorial','ids',?)", (player, encoded))
    db.conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,'profile','guides_completed',1)", (player,))
    if is_enrolled(player) == "active":
        # If the code is entered before the windmill, the next login starts in
        # the plaza. A player already travelling or revisiting the intro keeps their spot.
        db.conn.execute("UPDATE private_locations SET scene=? WHERE player_id=? AND scene=?",
                        (PLAZA, player, SCENE))
        departed(session)
