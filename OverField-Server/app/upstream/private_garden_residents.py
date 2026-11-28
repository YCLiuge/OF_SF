"""Home garden residents occupy checked furniture seats and retain the owner's native outfit."""
from network.msg_id import MsgId
from private_furniture_chairs import controllers, resolve, vacate
from private_arcade_wallet import wallet
from private_channels import HOME, owner_for
from proto import net_pb2 as pb
from realm_uids import public_uid
from utils import db
from utils.pb_create import active_outfit, make_SceneCharacterOutfitPreset
from utils.res_loader import res


def setup():
    db.conn.execute("""CREATE TABLE IF NOT EXISTS garden_residents(
        owner INTEGER NOT NULL,character INTEGER NOT NULL,furniture INTEGER NOT NULL,seat INTEGER NOT NULL,
        PRIMARY KEY(owner,character),UNIQUE(owner,furniture,seat)) WITHOUT ROWID""")


def find(owner,character):
    return db.conn.execute("SELECT furniture,seat FROM garden_residents WHERE owner=? AND character=?",
                           (owner,character)).fetchone()


def furniture(scene,channel,instance):
    row=db.conn.execute("SELECT player_id,furniture_detail_blob FROM furnitures WHERE scene_id=? AND channel_id=? AND furniture_id=?",
                        (scene,channel,instance)).fetchone()
    if row:
        return row[0],pb.FurnitureDetailsInfo.FromString(row[1]).furniture_item_id
    return None


def resident_seat(instance, template, stored_seat):
    for handle, offset, count in controllers(instance, template):
        if offset <= stored_seat < offset + count:
            return handle, stored_seat - offset
    return None


def occupant(owner,fid,seat):
    return db.conn.execute("SELECT character FROM garden_residents WHERE owner=? AND furniture=? AND seat=?",
                           (owner,fid,seat)).fetchone()


def character_message(owner,cid,fid,seat):
    result=pb.ScenePlacedCharacter(character_id=cid,furniture_id=fid,seat_id=seat)
    raw=db.get_characters(owner,cid)
    if raw:
        char=pb.Character.FromString(raw[0])
        make_SceneCharacterOutfitPreset(owner,active_outfit(char),result.outfit_preset)
    return result


def snapshot(s,data):
    if s.scene_id!=HOME or s.dungeon[0]:return
    owner=owner_for(s.channel_id)
    if owner is None:return
    rows = db.conn.execute(
        "SELECT r.character,r.furniture,r.seat,f.furniture_detail_blob FROM garden_residents r "
        "JOIN furnitures f ON f.scene_id=? AND f.channel_id=? AND f.player_id=r.owner AND f.furniture_id=r.furniture "
        "WHERE r.owner=? ORDER BY r.character", (HOME, s.channel_id, owner),
    )
    for cid, fid, seat, raw in rows:
        template = pb.FurnitureDetailsInfo.FromString(raw).furniture_item_id
        target = resident_seat(fid, template, seat)
        if target:
            data.placed_characters.add().CopyFrom(character_message(owner, cid, *target))


def own_residents(player,result):
    result.extend(cid for cid, in db.conn.execute("SELECT character FROM garden_residents WHERE owner=? ORDER BY character",(player,)))


def publish(s,notice):
    recipients=set(s.social_rooms.get((HOME,public_uid(s.player_id)),()))
    # Native recall from the team editor can originate in a different scene.
    recipients.add(s)
    for peer in recipients:
        if peer.running:peer.send(MsgId.GardenPlaceCharacterNotice,notice,0)


def recall(s,cid):
    db.conn.execute("DELETE FROM garden_residents WHERE owner=? AND character=?",(s.player_id,cid))
    publish(s,pb.GardenPlaceCharacterNotice(status=pb.StatusCode_OK,remove_character_id=cid))


def clear_furniture(s, fid, template):
    if s.scene_id != HOME:
        return
    if s.channel_id == public_uid(s.player_id):
        residents = db.conn.execute("SELECT character FROM garden_residents WHERE owner=? AND furniture=?",
                                    (s.player_id, fid)).fetchall()
        for cid, in residents:
            recall(s, cid)
    peers = s.social_rooms.get((HOME, s.channel_id), ())
    s.commit_callbacks.extend(vacate(peers, fid, template))


def can_display(pid,cid):
    row=res.index("Character","character").get(cid,{})
    tiers=res.index("Character","character_achieve_reward").get(row.get("achieve_reward_i_d"),{}).get("achieve_reward_info",())
    position=int(res.index("GlobalConfig","config","key")["Character_HomeDisplay_Condition"]["values"][0])-1
    if not 0<=position<len(tiers):return False
    threshold=tiers[position]
    return wallet(pid,threshold["unlock_item_i_d"])>=threshold["unlock_item_count"]


def place(s,req,rsp):
    pid,cid=s.player_id,req.character_id
    if not cid:return pb.StatusCode_BAD_REQ
    current=find(pid,cid)
    rsp.character_id,rsp.furniture_id,rsp.seat_id,rsp.is_remove=cid,req.furniture_id,req.seat_id,req.is_remove
    if req.is_remove:
        if not current:
            return pb.StatusCode_FURNITURE_NOT_EXIST
        placed = furniture(HOME, public_uid(pid), current[0])
        target = resident_seat(current[0], placed[1], current[1]) if placed else None
        # Previously a bare furniture ID referred to a seat on the primary controller.
        old = current if target and target[0] == -current[0] else None
        if req.furniture_id and (req.furniture_id, req.seat_id) not in (target, old):
            return pb.StatusCode_FURNITURE_NOT_EXIST
        rsp.furniture_id, rsp.seat_id = target or current
        recall(s,cid)
        return pb.StatusCode_OK
    if s.scene_id!=HOME or s.dungeon[0] or s.channel_id!=public_uid(pid):
        return pb.StatusCode_GARDEN_PLACE_CHARACTER_CONDITION_NOT_MET
    target = resolve(HOME, s.channel_id, req.furniture_id)
    if target is None:
        return pb.StatusCode_BAD_REQ if furniture(HOME, s.channel_id, req.furniture_id) else pb.StatusCode_FURNITURE_NOT_EXIST
    if target.owner != pid:
        return pb.StatusCode_FURNITURE_NOT_EXIST
    if not 0 <= req.seat_id < target.count:
        return pb.StatusCode_BAD_REQ
    rsp.furniture_id = target.handle
    if not db.get_characters(pid,cid):return pb.StatusCode_CharNotExist
    if cid==db.get_players_info(pid,"team")[0][0]:return pb.StatusCode_CHARACTER_IN_TEAM
    if not can_display(pid,cid):return pb.StatusCode_GARDEN_PLACE_CHARACTER_CONDITION_NOT_MET
    if current:return pb.StatusCode_GARDEN_PLACE_CHARACTER_ALREADY
    location = (target.handle, req.seat_id)
    stored_seat = target.first_seat + req.seat_id
    if occupant(pid, target.instance, stored_seat) or any(peer.home_seat==location for peer in s.social_rooms.get((HOME,s.channel_id),())):
        return pb.StatusCode_FURNITURE_OCCUPY
    db.conn.execute("INSERT INTO garden_residents VALUES(?,?,?,?)", (pid, cid, target.instance, stored_seat))
    notice=pb.GardenPlaceCharacterNotice(status=pb.StatusCode_OK,character=character_message(pid,cid,*location))
    publish(s,notice)
    return pb.StatusCode_OK
