"""Project restored actors onto compatible PC models when an older client visits the same scene."""
from hidden_characters import BODY_DONORS, REQUIRES_RESOURCES, ROLES
from network.msg_id import MsgId
from utils.res_loader import res


_DONORS = {key: donor for key, (donor, _) in ROLES.items()} | BODY_DONORS


def _actors(message, msg_id):
    if msg_id == MsgId.SceneDataNotice:
        return message.data.players, message.data.placed_characters
    actions = [action for entry in message.data for action in entry.server_data]
    return ([a.player for a in actions if a.HasField("player")],
            [a.character for a in actions if a.HasField("character")])


def _outfit(member, key):
    cfg = res.index("Character", "character")[_DONORS[key]]
    outfit = member.outfit_preset
    outfit.Clear()
    outfit.hat = cfg.get("hat_i_d", 0)
    outfit.hair, outfit.clothes = cfg["hair_i_d"], cfg["cloth_i_d"]


def legacy_scene(message, msg_id):
    """Usually return the unmodified shared message, cloning only when an affected actor is present."""
    if msg_id == MsgId.PlayerSceneSyncDataNotice:
        def records(msg):
            return (r for entry in msg.data for frame in entry.data for r in frame.char_recorder_data_lst)
        if not any(r.char_id in REQUIRES_RESOURCES for r in records(message)):
            return message
        clone = type(message)()
        clone.CopyFrom(message)
        for record in records(clone):
            record.char_id = _DONORS.get(record.char_id, record.char_id)
        return clone
    if msg_id not in (MsgId.SceneDataNotice, MsgId.ServerSceneSyncDataNotice):
        return message
    players, placed = _actors(message, msg_id)
    if (not any(m.char_id in REQUIRES_RESOURCES for p in players for _, m in p.team.ListFields())
            and not any(c.character_id in REQUIRES_RESOURCES for c in placed)):
        return message
    clone = type(message)()
    clone.CopyFrom(message)
    players, placed = _actors(clone, msg_id)
    for player in players:
        for _, member in player.team.ListFields():
            if member.char_id in REQUIRES_RESOURCES:
                _outfit(member, member.char_id)
                member.char_id = _DONORS[member.char_id]
    for member in placed:
        if member.character_id in REQUIRES_RESOURCES:
            _outfit(member, member.character_id)
            member.character_id = _DONORS[member.character_id]
    return clone
