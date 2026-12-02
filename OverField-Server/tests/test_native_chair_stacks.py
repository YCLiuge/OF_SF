"""Wearable chair chains through the national client's request and snapshot messages."""
import argparse
from contextlib import ExitStack
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login, next_msg
from test_native_gacha import call


def run(root, resources):
    ids = LocalIdentity(root / "identity.sqlite3")
    service = LocalGameService(ids, root, resources, port=0)
    seq = count(40)

    def request(sock, name, **fields):
        return call(sock, name, next(seq), **fields)

    def chair(player):
        return 100_000_000_000 + player[1] * 1000 + 22

    def sit(player, owner, sitting=True):
        return request(player[0], "SceneSitChair", chair_id=chair(owner), is_sit=sitting).status

    def equip(player, item):
        preset = pb.OutfitPreset(pend_pelvis=item)
        assert request(player[0], "OutfitPresetUpdate", char_id=101001, preset=preset).status == pb.StatusCode_OK

    def chairs(snapshot):
        return [(seat.chair_id, seat.player_id) for seat in snapshot.chair_info_list]

    def enter(player, channel):
        rsp = request(player[0], "ChangeSceneChannel", scene_id=9999, channel_label=channel)
        assert rsp.status == pb.StatusCode_OK
        return chairs(next_msg(player[0], MsgId.SceneDataNotice, pb.SceneDataNotice).data)

    def events(observer):
        # Ping follows earlier chair broadcasts on the same ordered socket.
        packet = next(seq)
        sock = observer[0]
        sock.sendall(encode(MsgId.PlayerPingReq, pb.PlayerPingReq().SerializeToString(), packet))
        seats, transfers = [], []
        for _ in range(256):
            header, payload = receive(sock)
            if header.packet_id == packet and header.msg_id == MsgId.PlayerPingRsp:
                return seats, transfers
            if header.msg_id == MsgId.SceneSitChairRsp:
                rsp = pb.SceneSitChairRsp.FromString(payload)
                seats.append((rsp.chair_id, rsp.player_id, rsp.is_sit))
            if header.msg_id == MsgId.ServerSceneSyncDataNotice:
                notice = pb.ServerSceneSyncDataNotice.FromString(payload)
                for player in notice.data:
                    transfers.extend((player.player_id, entry.action_type) for entry in player.server_data
                                     if entry.action_type in (pb.SceneActionType_ENTER, pb.SceneActionType_LEAVE))
        raise AssertionError("No ping barrier")

    service.start()
    try:
        with ExitStack() as sockets:
            def connect(name):
                profile = ids.create_profile(name)
                sock, _, uid = login(service.port, ids.issue_ticket(*profile))
                sockets.enter_context(sock)
                _, notice = join_after_intro(sock)
                return (sock, uid), chairs(notice.data)

            # Login order is the reverse of support order. Join two stacks
            # while the new owner is seated and the new rider carries a passenger.
            top, _ = connect("叠高丁")
            upper, _ = connect("叠高丙")
            middle, _ = connect("叠高乙")
            base, _ = connect("叠高甲")
            for player, item in ((base,4645001), (middle,4645004), (upper,4645001), (top,4645004)):
                equip(player, item)
            assert sit(top, upper) == pb.StatusCode_OK
            assert sit(middle, base) == pb.StatusCode_OK
            assert sit(upper, middle) == pb.StatusCode_OK
            stack = [(chair(base),middle[1]), (chair(middle),upper[1]), (chair(upper),top[1])]
            observer, snapshot = connect("叠高旁观")
            assert snapshot == stack
            events(observer)
            assert sit(upper, middle) == pb.StatusCode_OK
            assert sit(base, top) == pb.StatusCode_CHAIR_LOOP
            assert sit(top, base) == pb.StatusCode_PlayerSitOtherChair
            assert sit(observer, middle) == pb.StatusCode_ChairSeatTaken
            assert enter(middle, 1) == stack
            assert events(observer) == ([], [])

            # Voluntary dismount and outfit changes detach exactly one edge.
            assert sit(middle, base, False) == pb.StatusCode_OK
            assert events(observer)[0] == [(chair(base), middle[1], False)]
            assert enter(observer, 1) == stack[1:]
            assert sit(middle, base) == pb.StatusCode_OK
            equip(middle, 0)
            assert events(observer)[0] == [(chair(base), middle[1], True), (chair(middle), upper[1], False)]
            assert set(enter(observer, 1)) == {stack[0], stack[2]}
            equip(middle, 4645001)
            assert sit(upper, middle) == pb.StatusCode_OK

            # A moving middle player must not take either neighbor to the new room.
            assert enter(middle, 2) == []
            assert enter(observer, 1) == stack[2:]
            assert sit(observer, middle) == pb.StatusCode_PlayerChairRemoved
            assert sit(middle, middle) == pb.StatusCode_CHAIR_LOOP
            assert enter(middle, 1) == stack[2:]
            assert sit(middle, base) == pb.StatusCode_OK
            assert sit(upper, middle) == pb.StatusCode_OK
            assert enter(observer, 1) == stack
            middle[0].close()
            for owner, rider in ((base, middle), (middle, upper)):
                notice = next_msg(observer[0], MsgId.SceneSitChairRsp, pb.SceneSitChairRsp)
                assert (notice.chair_id, notice.player_id, notice.is_sit) == (chair(owner), rider[1], False)
            assert enter(observer, 1) == stack[2:]
            assert sit(observer, base) == pb.StatusCode_OK
    finally:
        service.stop()
    print("PASS four-player wearable chair chains, late join, occupied seats, cycles, channel, outfit and disconnect.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as state:
        run(Path(state), parser.parse_args().resources)
