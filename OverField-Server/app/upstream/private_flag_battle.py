"""Native overworld battle and scenic flags, with role-specific map state."""
from private_request import cache_after_commit, set_after_commit
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils.res_loader import res
from utils import db
from utils.pb_create import make_QuestNotice

_NORMAL = pb.EMissionType_NormalBattle
_SPECIAL = frozenset((pb.EMissionType_DefenderBattle, pb.EMissionType_GatherBattle))
_MISSION_TYPES = _SPECIAL | {_NORMAL}
_flag_cache = None


def battle_flags(scene):
    """Map the scene's authored battle IDs to their mission type and flag ID."""
    global _flag_cache
    rows = res.index("Flag", "flag")
    normal_nodes = res["NormalMonsterNodes"]["normal_battles"]
    if _flag_cache is None or _flag_cache[0] is not rows or _flag_cache[1] is not normal_nodes:
        maps = {}
        for row in rows.values():
            for stage in row["flag_group_info"]:
                kind = stage.get("new_mission_type", _NORMAL)
                battle = stage["relation_i_d"]
                if (kind not in _MISSION_TYPES or stage["index"] != 1
                        or not stage.get("is_item_unlock")
                        or kind == _NORMAL and str(battle) not in normal_nodes):
                    continue
                maps.setdefault(row.get("scene_i_d"), {})[battle] = (kind, row["i_d"])
        special_scenes = {battle: scene for scene, flags in maps.items()
                          for battle, (kind, _) in flags.items() if kind in _SPECIAL}
        _flag_cache = rows, normal_nodes, maps, special_scenes
    return _flag_cache[2].get(scene, {})


def special_battles():
    battle_flags(None)
    return _flag_cache[3]


def scenic_spots(scene):
    return {stage["relation_i_d"] for row in res.index("Flag","flag").values()
            if row.get("scene_i_d")==scene and row.get("icon_i_d")==3
            for stage in row["flag_group_info"] if stage.get("new_mission_type")==pb.EMissionType_ScenicSpot}


def finish_objectives(session, key):
    goals = (aid for aid,row in res.index("Achieve","achieve").items()
             if row.get("new_achieve_condition")==4 and row.get("param")==[key])
    notice = make_QuestNotice(session,goals)
    if notice:
        session.send(MsgId.QuestNotice,notice,0)


def open_scenic(session,req,rsp):
    pid,scene,spot = session.player_id,session.scene_id,req.battle_id
    if session.dungeon[0] or spot not in scenic_spots(scene) or req.battle_state!=pb.Start:
        return pb.StatusCode_BAD_REQ
    cfg = res.index("Scenic","scenic").get(spot)
    if not cfg or not cfg.get("first_reward_i_d"):
        return pb.StatusCode_CFG_NOT_FOUND
    first = db.conn.execute("INSERT OR IGNORE INTO player_kv(player_id,ns,k,v) VALUES(?,?,?,1)",
                            (pid,f"scenic_spots:{scene}",str(spot))).rowcount
    if first:
        from private_dungeons import grant, reward_items
        from private_region_devices import changed
        grant(session,reward_items(pid,cfg["first_reward_i_d"]),pb.ClaimQuestRewardRsp().items)
        changed(session, 11, spot)
    finish_objectives(session,spot)
    rsp.battle_data.battle_id = spot
    rsp.battle_data.type = req.mission_type
    rsp.battle_data.state = pb.Finish
    rsp.battle_data.finish_times = 1
    rsp.battle_data.voice_id = cfg.get("guide_voice",0)
    return pb.StatusCode_OK


def rows(pid, scene):
    return db.conn.execute("SELECT k,v FROM player_kv WHERE player_id=? AND ns=?",
                           (pid,f"flag_wins:{scene}"))


def fill(session, data):
    for key, in db.conn.execute("SELECT k FROM player_kv WHERE player_id=? AND ns=?",
                                (session.player_id,f"scenic_spots:{session.scene_id}")):
        cfg = res.index("Scenic","scenic")[int(key)]
        data.flags.add(battle_id=int(key), type=pb.EMissionType_ScenicSpot, state=pb.Finish, finish_times=1,
                       voice_id=cfg.get("guide_voice",0))
    flags = battle_flags(session.scene_id)
    for key, amount in rows(session.player_id, session.scene_id):
        battle = int(key)
        kind = flags.get(battle, (_NORMAL, 0))[0]
        data.flags.add(battle_id=battle, type=kind, state=pb.Finish, finish_times=int(amount))


def first_special_reward(session, flag_id, rsp):
    from private_encounter_gifts import TEMPLATE
    from private_field_activities import ENCOUNTER, create_chest, show_chest

    index = create_chest(session, ENCOUNTER, TEMPLATE)
    show_chest(session, index, rsp.dynamic_treasure_box_base_info)
    session.send(MsgId.FlagUnLockRemoveNotice,
                 pb.FlagUnLockRemoveNotice(status=pb.StatusCode_OK, flag_ids=[flag_id]), 0)


def update(session, req, rsp, packet_id):
    scene, pid = session.scene_id, session.player_id
    if req.mission_type==pb.EMissionType_ScenicSpot:
        return open_scenic(session,req,rsp)
    if req.mission_type not in _MISSION_TYPES:
        return pb.StatusCode_MODULE_CLOSE
    configured = battle_flags(scene).get(req.battle_id)
    if session.dungeon[0] or configured is None or req.mission_type != configured[0]:
        return pb.StatusCode_BAD_REQ
    key = (scene,req.battle_id)
    active = getattr(session,"active_flag",None)
    receipt = (packet_id,key,req.battle_state)
    receipts = getattr(session,"flag_receipts",None)
    if packet_id and receipts is not None and receipt in receipts:
        rsp.ParseFromString(receipts[receipt])
        return pb.StatusCode_OK
    wins = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns=? AND k=?",
                           (pid, f"flag_wins:{scene}", str(req.battle_id))).fetchone()
    amount = int(wins[0]) if wins else 0
    if req.battle_state == pb.Start:
        if active not in (None,key):
            return pb.StatusCode_BAD_REQ
        set_after_commit(session, "active_flag", key)
    elif req.battle_state in (pb.Finish,pb.Fail,pb.Close,pb.Reset):
        if active!=key:
            return pb.StatusCode_BAD_REQ
        set_after_commit(session, "active_flag", None)
        if req.battle_state==pb.Finish:
            amount+=1
            db.conn.execute("INSERT OR REPLACE INTO player_kv(player_id,ns,k,v) VALUES(?,?,?,?)",
                            (pid,f"flag_wins:{scene}",str(req.battle_id),str(amount)))
            # The national quest conditions for a cleared flag use its battle ID.
            finish_objectives(session, req.battle_id)
            if amount == 1 and req.mission_type in _SPECIAL:
                first_special_reward(session, configured[1], rsp)
    else:
        return pb.StatusCode_BAD_REQ
    rsp.battle_data.battle_id = req.battle_id
    rsp.battle_data.type = req.mission_type
    rsp.battle_data.state = req.battle_state
    rsp.battle_data.finish_times = amount
    if packet_id:
        cache_after_commit(session, "flag_receipts", receipt, rsp.SerializeToString(), limit=128)
    return pb.StatusCode_OK
