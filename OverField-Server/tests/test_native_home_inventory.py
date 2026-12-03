"""Reproduce the CN furniture picker after a channel change and the house owner's storage training."""
import argparse
from pathlib import Path

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from private_entitlements import FURNITURE_COPIES
from realm_rules import configure
from test_game_realm import login, temporary_realm
from utils import db
from utils.pb_create import make_item

ARCADE = 5044007


def request(sock, name, **fields):
    """Record asynchronous inventory updates along with the reply, in wire order."""
    message = getattr(pb, name + "Req")(**fields)
    sock.sendall(encode(getattr(MsgId, name + "Req"), message.SerializeToString(), 92)
                 + encode(MsgId.PlayerPingReq, pb.PlayerPingReq().SerializeToString(), 93))
    reply, totals, releases = None, [], []
    while True:
        header, body = receive(sock)
        if header.msg_id == getattr(MsgId, name + "Rsp") and header.packet_id == 92:
            reply = getattr(pb, name + "Rsp").FromString(body)
        elif header.msg_id == MsgId.PackNotice:
            totals.extend(detail.main_item.base_item.num for detail in pb.PackNotice.FromString(body).items
                          if detail.main_item.item_id == ARCADE)
        elif header.msg_id == MsgId.FurnitureItemChangeNotice:
            change = pb.FurnitureItemChangeNotice.FromString(body)
            assert change.status == pb.StatusCode_OK
            if change.furniture_item_info.item_id == ARCADE:
                releases.append(change.furniture_item_info.num)
        elif header.msg_id == MsgId.PlayerPingRsp and header.packet_id == 93:
            assert reply is not None, name
            return reply, totals, releases


def run(state, resources):
    configure(state, {"home_furniture_limit": 2})
    ident = LocalIdentity(state / "identity.sqlite3")
    owner, visitor = [ident.create_profile(name) for name in ("街机核验", "家园核验")]
    game = LocalGameService(ident, state, resources, port=0)
    ok = pb.StatusCode_OK

    def connect(profile):
        sock, _, uid = login(game.port, ident.issue_ticket(*profile))
        main, totals, _ = request(sock, "PlayerMainData")
        assert main.status == ok
        occupied = {item.item_id: item.num for item in main.furniture_item_info}
        return sock, uid, totals, occupied

    def switch(sock, channel):
        result = request(sock, "ChangeSceneChannel", scene_id=9999, channel_label=channel)
        assert result[0].status == ok
        return result

    def place(sock, fid=0):
        return request(sock, "PlaceFurniture", furniture_id=fid, furniture_item_id=ARCADE)

    def capacity(sock):
        reply, _, _ = request(sock, "GetGardenInfo")
        assert reply.status == ok
        return reply.garden_info.furniture_limit_num

    game.start()
    try:
        a, uid, totals, occupied = connect(owner)
        b, other, _, _ = connect(visitor)
        with a, b:
            assert totals == [FURNITURE_COPIES] and ARCADE not in occupied
            switch(a, 1)
            held, totals, _ = request(a, "HandingFurniture", item_id=ARCADE)
            assert held.status == ok and totals == [FURNITURE_COPIES]
            assert place(a, held.furniture_id)[0].status == ok
            with game.lock:
                assert pb.ItemDetail.FromString(db.get_item_detail(uid, ARCADE)).main_item.base_item.num == FURNITURE_COPIES-1
            recovered, totals, releases = request(a, "TakeOutFurniture", furniture_id=held.furniture_id,
                                                   is_put_in_package=True)
            assert recovered.status == ok and totals == [FURNITURE_COPIES] and releases == [1]
            with game.lock, db.conn:
                db.set_item_detail(uid, make_item(ARCADE, 1, uid).SerializeToString(), ARCADE)
            held, totals, releases = request(a, "HandingFurniture", item_id=ARCADE)
            assert held.status == ok and totals == [1] and not releases
            assert place(a, held.furniture_id)[0].status == ok
            # Create callback reserved one copy. The UI uses owned - reserved prior to sending a request.
            reserved = 1
            _, totals, releases = switch(a, 2)
            assert totals == [1] and releases == [1] and totals[-1] - (reserved - sum(releases)) == 1
            assert switch(a, 2)[2] == []
            held, totals, _ = request(a, "HandingFurniture", item_id=ARCADE)
            assert held.status == ok and totals == [1]
            assert request(a, "TakeOutHandingFurniture", furniture_id=held.furniture_id)[2] == []
            switch(a, uid)
            placed = place(a)[0]
            fid = placed.furniture_details_info.furniture_id
            assert placed.status == ok
            switch(b, uid)
            assert capacity(a) == capacity(b) == 200000
            # Seed the exact training tier and an existing high-load layout. Keep object quotas independent.
            with game.lock, db.conn:
                db.conn.execute("INSERT INTO realm_life_study(player,kind,skill,level,start,due) VALUES(?,?,?,?,?,?)",
                                (uid, pb.LIFE_TYPE_Making, 34200, 0, 1, 4000000000))
                db.conn.execute("INSERT INTO realm_life_study(player,kind,skill,level) VALUES(?,?,?,?)",
                                (other, pb.LIFE_TYPE_Making, 34200, 10))
                for index in range(399):
                    obj = pb.FurnitureDetailsInfo(furniture_id=200000 + index, furniture_item_id=ARCADE)
                    db.set_furniture(9999, uid, other, obj.furniture_id, obj.SerializeToString())
            assert capacity(b) == 200000
            with game.lock, db.conn:
                db.set_item_detail(uid, make_item(ARCADE, 2, uid).SerializeToString(), ARCADE)
            assert place(a)[0].status == pb.StatusCode_FurnitureNumLimit
            with game.lock, db.conn:
                db.conn.execute("UPDATE realm_life_study SET level=1,start=0,due=0 WHERE player=?", (uid,))
            assert capacity(b) == capacity(a) == 210000
            second = place(a)[0]
            assert second.status == ok
            assert place(a)[0].status != ok  # 2 owner objects, regardless of the remaining weight budget.
            assert request(a, "GardenFurnitureSave", scheme_id=0)[0].status == ok
            rep, totals, release = request(a, "TakeOutFurniture", furniture_id=second.furniture_details_info.furniture_id,
                                          is_put_in_package=True)
            assert rep.status == ok and totals == [3] and release == [1]
            with game.lock, db.conn:
                db.conn.execute("UPDATE realm_life_study SET level=0 WHERE player=?", (uid,))
            assert request(a, "GardenFurnitureApplyScheme", scheme_id=0)[0].status == pb.StatusCode_FurnitureNumLimit
            with game.lock, db.conn:
                db.conn.execute("UPDATE realm_life_study SET level=1 WHERE player=?", (uid,))
            assert request(a, "GardenFurnitureApplyScheme", scheme_id=0)[0].status == ok
            assert request(a, "TakeOutFurniture", furniture_id=second.furniture_details_info.furniture_id,
                           is_put_in_package=True)[0].status == ok
            switch(b, other)
            assert capacity(b) == 300000
            # A legacy save can contain a placed object without a free-stack row.
            with game.lock, db.conn:
                db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (uid, ARCADE))
                db.conn.execute("UPDATE realm_life_study SET level=1,start=1,due=2 WHERE player=?", (uid,))
        game.stop()
        game.start()
        b, _, _, _ = connect(visitor)
        with b:
            switch(b, uid)
            assert capacity(b) == 220000  # owner is offline and training is due
        a, again, totals, occupied = connect(owner)
        with a:
            assert again == uid and totals == [FURNITURE_COPIES] and occupied[ARCADE] == 1
            switch(a, uid)
            reply, totals, release = request(a, "TakeOutFurniture", furniture_id=fid, is_put_in_package=True)
            assert reply.status == ok and totals == [FURNITURE_COPIES] and release == [1]
            retry, _, release = request(a, "TakeOutFurniture", furniture_id=fid, is_put_in_package=True)
            assert retry.status != ok and not release
    finally:
        game.stop()
    print("PASS public arcade picker after switch, occupied legacy furniture, duplicate refunds, "
          "storage skill before/after completion, offline owner, guest isolation, weight and object quotas.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    args = parser.parse_args()
    with temporary_realm() as state:
        run(state, args.resources)
