"""Timed effects carried by native PlayerBuff and scene action packets."""
import time

from network.msg_id import MsgId
from private_crafts import payments, save_pack
from private_request import set_after_commit
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res


# The November GlobalBuff table defines one effect per family. The ten item
# descriptions specify their durations in the order 1, 3, 7, 30, 15 days.
CROSS_DRESS = {pb.ESexType_Male: 481, pb.ESexType_Female: 491}
POTIONS = {base + offset: (base, days * 86400)
           for base in CROSS_DRESS.values() for offset, days in enumerate((1, 3, 7, 30, 15))}
POTIONS[471] = (471, 600)
FOOD = pb.PlayerBuff.BuffSystemType_LIFE
GLOBAL = pb.PlayerBuff.BuffSystemType_GLOBAL
NAMES = {FOOD: "food_buff", GLOBAL: "global_buff"}
SCENE_FIELDS = {FOOD: "food_buff_ids", GLOBAL: "global_buff_ids"}
SCENE_ACTIONS = {
    FOOD: (pb.SceneActionType_REMOVE_FOOD_BUFF, pb.SceneActionType_ADD_FOOD_BUFF),
    GLOBAL: (pb.SceneActionType_REMOVE_GOLBAL_BUFF, pb.SceneActionType_ADD_GOLBAL_BUFF),
}


def states(player):
    return {kind: {int(key): int(end) for key, end in db.conn.execute(
        "SELECT k,v FROM player_kv WHERE player_id=? AND ns=?", (player, name))}
        for kind, name in NAMES.items()}


def can_cross_dress(player, sex):
    effect = CROSS_DRESS.get(sex)
    if effect is None:
        return False
    row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='global_buff' AND k=?",
                          (player, str(effect))).fetchone()
    return bool(row and int(row[0]) > int(time.time()))


def fill_scene(actor, data):
    now = int(time.time())
    for kind, buffs in data.items():
        values = getattr(actor, SCENE_FIELDS[kind])
        del values[:]
        values.extend(key for key, end in buffs.items() if end > now)


def next_expiry(session, data):
    first = min((end for buffs in data.values() for end in buffs.values()), default=0)
    set_after_commit(session, "next_consumable_expiry", first)


def scene_changes(session, kind, keys, added):
    if not keys:
        return
    notice = pb.ServerSceneSyncDataNotice(status=pb.StatusCode_OK)
    record = notice.data.add(player_id=session.player_id).server_data.add(action_type=SCENE_ACTIONS[kind][added])
    getattr(record.player, SCENE_FIELDS[kind]).extend(keys)
    if session.dungeon[0]:
        session.send(MsgId.ServerSceneSyncDataNotice, notice, 0)
    else:
        session.broadcast_scene((session.scene_id, session.channel_id), MsgId.ServerSceneSyncDataNotice,
                                notice, room_team=getattr(session, "mp_room_team", 0))


def expire(session, data, now, notify):
    player = session.player_id
    notice = pb.PlayerBuffNotice(status=pb.StatusCode_OK)
    removed_costumes = set()
    for kind, buffs in data.items():
        expired = [key for key, end in buffs.items() if end <= now]
        if not expired:
            continue
        db.conn.executemany("DELETE FROM player_kv WHERE player_id=? AND ns=? AND k=?",
                            [(player, NAMES[kind], str(key)) for key in expired])
        if kind == GLOBAL:
            removed_costumes.update(expired)
        group = notice.player_buffs.add(system_type=kind)
        for key in expired:
            del buffs[key]
            group.buff_lst.add(buff_id=key, end_time=0)
        if notify:
            scene_changes(session, kind, expired, False)
    if not notice.player_buffs:
        return
    if notify:
        session.send(MsgId.PlayerBuffNotice, notice, 0)
    if removed_costumes.intersection(CROSS_DRESS.values()):
        from private_appearance import remove_expired_outfits
        remove_expired_outfits(session, removed_costumes, notify)


def login(session, result):
    data = states(session.player_id)
    expire(session, data, int(time.time()), False)
    for kind, buffs in data.items():
        group = result.player_buffs.add(system_type=kind)
        for key, end in buffs.items():
            group.buff_lst.add(buff_id=key, end_time=end)
    next_expiry(session, data)


def tick(session):
    deadline = getattr(session, "next_consumable_expiry", 0)
    if deadline and deadline <= int(time.time()):
        data = states(session.player_id)
        expire(session, data, int(time.time()), True)
        session.commit_callbacks.append((fill_scene, (session.scene_player, data)))
        next_expiry(session, data)


def use(session, req, rsp):
    if not req.num or req.choose_item_id:
        return pb.StatusCode_BAD_REQ
    foods = res.index("Cooking", "cook_affect")
    dish = foods.get(req.item_id)
    if dish:
        kind, key, duration = FOOD, dish["buff_i_d"], dish["food_effect_type_param"]
    elif req.item_id in POTIONS:
        kind = GLOBAL
        key, duration = POTIONS[req.item_id]
    else:
        return pb.StatusCode_CFG_NOT_FOUND
    player = session.player_id
    changes, status = payments(player, {req.item_id: req.num})
    if changes is None:
        return status
    now = int(time.time())
    data = states(player)
    buffs = data[kind]
    end = max(now, buffs.get(key, 0)) + duration * req.num
    if end > 253402300799:  # Last second representable by the client's DateTime.
        return pb.StatusCode_BAD_REQ
    expire(session, data, now, True)
    replaced = [old for old in buffs if dish and old != key and
                foods[old]["new_cook_food_affect_type"] == dish["new_cook_food_affect_type"]]
    group_notice = pb.PlayerBuffNotice(status=pb.StatusCode_OK)
    group = group_notice.player_buffs.add(system_type=kind)
    for old in replaced:
        db.conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns=? AND k=?", (player, NAMES[kind], str(old)))
        group.buff_lst.add(buff_id=old, end_time=0)
        del buffs[old]
    db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,?,?,?)", (player, NAMES[kind], str(key), end))
    buffs[key] = end
    group.buff_lst.add(buff_id=key, end_time=end)
    save_pack(session, changes)
    session.send(MsgId.PlayerBuffNotice, group_notice, 0)
    scene_changes(session, kind, replaced, False)
    scene_changes(session, kind, [key], True)
    session.commit_callbacks.append((fill_scene, (session.scene_player, data)))
    next_expiry(session, data)
    if dish:
        from private_bless_tasks import record
        record(session, 75, amount=req.num)
    return pb.StatusCode_OK
