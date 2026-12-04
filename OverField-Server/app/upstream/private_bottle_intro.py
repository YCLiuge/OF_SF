"""The retail opening scene's single area device and authoritative windmill handoff."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res

SCENE = 100
PLAZA = 9999
DEVICE = 101
# Double jump, glider, ultimate, recall, sprint and garden umbrella controls.
TUTORIAL_FUNCTIONS = frozenset(range(101000000, 101000006))


def set_device(session, area_id, state, result):
    if session.scene_id != SCENE or session.dungeon[0] or area_id != DEVICE:
        return pb.StatusCode_BAD_REQ
    from private_map_progress import rebuild, device_opened
    rebuild(session.player_id)
    raw = db.get_area(session.player_id,SCENE,DEVICE)
    if raw:
        result.area.ParseFromString(raw)
    else:
        result.area.area_id = DEVICE
        result.area.level = 1
    if not raw or result.area.area_state != state:
        result.area.area_state = state
        db.set_area(session.player_id,SCENE,DEVICE,result.area.SerializeToString())
    if state == pb.AreaData.Unlock:
        device_opened(session, area_id)
    return pb.StatusCode_OK


def departed(session):
    # An exit marker lets the client's final delayed telemetry arrive just after its scene change.
    db.conn.execute("UPDATE player_kv SET v='departed' WHERE player_id=? AND ns='profile' "
                    "AND k='bottle_intro' AND v='active'",(session.player_id,))


def is_enrolled(player):
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='profile' AND k='bottle_intro'",
                          (player,)).fetchone()
    return row[0] if row else None


def in_tutorial(session):
    return session.scene_id == SCENE and is_enrolled(session.player_id) == "active"


def panel_items():
    items = res.index("Item", "item")
    return {row["item_i_d"] for row in res.index("PlayerUnlock", "player_unlock").values()
            if row["i_d"] not in TUTORIAL_FUNCTIONS
            and items.get(row["item_i_d"], {}).get("new_bag_item_tag") == pb.EBagItemTag_UnlockItem}


def enter_plaza(session, *, sync_unlocks=False):
    if session.scene_id != PLAZA or is_enrolled(session.player_id) != "active":
        return
    from private_first_quest import STEPS, saved
    from private_story_starter import grant_starter

    player = session.player_id
    previous_quest = saved(player, STEPS[0]) if sync_unlocks else None
    reward = pb.GamePlayRewardRsp()
    if grant_starter(session, reward.items) != pb.StatusCode_OK:
        return
    departed(session)
    if not sync_unlocks:
        return

    # Scene[9999] uses UnlockQuest(100011). The windmill's tutorial report can
    # precede the scene change, so re-announce a quest already offered there.
    if previous_quest is not None:
        session.send(MsgId.QuestNotice, pb.QuestNotice(status=pb.StatusCode_OK, quests=[previous_quest]), 0)

    # The warehouse snapshots hid these stored unlocks while SceneGuide was active.
    # A fresh starter award already announces any new unlock item in its own pack.
    acquired = {item.main_item.item_id for item in reward.items}
    pack = pb.PackNotice(status=pb.StatusCode_OK)
    for item in sorted(panel_items() - acquired):
        raw = db.get_item_detail(player, item_id=item)
        if raw:
            pack.items.add().ParseFromString(raw)
    if pack.items:
        session.send(MsgId.PackNotice, pack, 0)

    from private_entitlements import FURNITURE_UNLOCK
    from private_request import set_after_commit

    unlocks, = db.get_players_info(player, "unlock_functions")
    new_functions = [key for key in unlocks if key != FURNITURE_UNLOCK and key not in TUTORIAL_FUNCTIONS]
    session.send(MsgId.PlayerUnlockFunctionNotice, pb.PlayerUnlockFunctionNotice(
        status=pb.StatusCode_OK, unlock_functions=new_functions,
    ), 0)
    set_after_commit(session, "furniture_unlock_pending", FURNITURE_UNLOCK in unlocks)
