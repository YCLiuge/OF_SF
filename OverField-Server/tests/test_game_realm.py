"""Run the private realm through real TCP frames, a persistent SQLite backend and issued realm tickets."""
import argparse
from contextlib import closing, contextmanager
import os
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import Mock, patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive, decode_snappy, MAX_BODY
import struct
from local_identity import LocalIdentity


@contextmanager
def temporary_realm():
    directory = TemporaryDirectory()
    try:
        yield Path(directory.name)
    finally:
        # Windows can briefly retain the database file after the native workers exit.
        deadline = time.monotonic() + 2
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError as error:
                if (getattr(error, "winerror", None) != 32 or not error.filename
                        or Path(error.filename).name not in {"game.sqlite", "game.sqlite-shm", "game.sqlite-wal"}
                        or time.monotonic() >= deadline):
                    raise
                time.sleep(0.05)


def login(port,ticket,*,resource_version="5000-01-01-00-00-00",sdk_uid="", reconnect=False):
    c=socket.create_connection(("127.0.0.1",port),timeout=10)
    c.settimeout(15)
    req=pb.VerifyLoginTokenReq(login_token=ticket,sdk_uid=sdk_uid)
    c.sendall(encode(MsgId.VerifyLoginTokenReq,req.SerializeToString(),1))
    h,b=receive(c)
    assert h.msg_id==MsgId.VerifyLoginTokenRsp and h.packet_id==1
    auth=pb.VerifyLoginTokenRsp.FromString(b)
    if auth.status!=pb.StatusCode_OK:
        c.close();return None
    c.sendall(encode(MsgId.PlayerLoginReq,pb.PlayerLoginReq(resource_version=resource_version, is_reconnect=reconnect).SerializeToString(),2))
    h,b=receive(c);assert h.msg_id==MsgId.PlayerLoginRsp and h.packet_id==2
    info=pb.PlayerLoginRsp.FromString(b)
    assert info.status==pb.StatusCode_OK and info.player_name.strip() and info.region_name=="private"
    return c,info,auth.user_id


def next_msg(c,cmd,kind):
    for _ in range(160):
        head,body=receive(c)
        if head.msg_id==cmd:return kind.FromString(body)
    raise AssertionError(cmd)


def join(c):
    c.sendall(encode(MsgId.PlayerMainDataReq,pb.PlayerMainDataReq().SerializeToString(),3))
    main=next_msg(c,MsgId.PlayerMainDataRsp,pb.PlayerMainDataRsp)
    scene=next_msg(c,MsgId.SceneDataNotice,pb.SceneDataNotice)
    assert main.characters[0].character_id==101001 and main.player_name.strip()
    assert main.scene_id==scene.data.scene_id
    return main,scene


def join_after_intro(client):
    """Enter the plaza through the native scene switch for gameplay fixtures that start after the guide."""
    main, scene = join(client)
    if scene.data.scene_id == 100:
        request = pb.ChangeSceneChannelReq(scene_id=9999)
        client.sendall(encode(MsgId.ChangeSceneChannelReq, request.SerializeToString(), 9001))
        reply = next_msg(client, MsgId.ChangeSceneChannelRsp, pb.ChangeSceneChannelRsp)
        assert reply.status == pb.StatusCode_OK and reply.scene_id == 9999
        scene = next_msg(client, MsgId.SceneDataNotice, pb.SceneDataNotice)
        assert scene.data.scene_id == 9999
    return main, scene



def historical_names(root, resources):
    """Restore only the verified slot's name, including saves restored after the schema migration."""
    from local_identity import chosen_name, visible_nickname
    from utils import db

    root.mkdir()
    identity = LocalIdentity(root / "identity.sqlite3")
    labels = ("旧角色甲", "旧角色乙", "旧角色丙", "旧角色丁", "保留A")
    roles = [identity.create_profile(label) for label in labels]
    game = LocalGameService(identity, root, resources, port=0)
    ids = []
    game.start()
    try:
        for profile in roles:
            sock, _, pid = login(game.port, identity.issue_ticket(*profile))
            with sock:
                ids.append(pid)
    finally:
        game.stop()

    with closing(sqlite3.connect(root / "game.sqlite")) as saved, saved:
        saved.executemany("UPDATE players SET player_name=? WHERE player_id=?",
                          zip(("\u2800", "原有名字", "\u3164", "保留Ａ"), ids[:4]))
    with identity._write() as auth:
        for (slot, _), blank in zip(roles[1:4], (" ", "\u2800", "\u3164")):
            auth.execute("UPDATE profiles SET nickname=?,name_key=? WHERE slot=?", (blank,blank,slot))
        auth.execute("INSERT INTO realm_named_profiles VALUES(?)", (roles[1][0],))

    results = []
    for attempt in range(2):
        game.start()
        try:
            if attempt == 0:
                assert login(game.port, "unissued-name-test-ticket") is None
                # Both the account reservation and the character write must roll back on a failed login.
                with game.lock:
                    for index, supplied, original, saved_name in ((1, "上次读到的名字", " ", "原有名字"),
                                                                    (2, "\u2800", "\u2800", "\u3164")):
                        try:
                            with db.conn:
                                game._prepare_role(roles[index][0], supplied, (ids[index],))
                                raise RuntimeError("simulate failed admission")
                        except RuntimeError as exc:
                            assert str(exc) == "simulate failed admission"
                        assert identity.profile_name(roles[index][0]) == original
                        assert db.get_players_info(ids[index], "player_name")[0] == saved_name
            for index, profile in enumerate(roles):
                sock, info, pid = login(game.port, identity.issue_ticket(*profile))
                with sock:
                    main, _ = join(sock)
                    name = info.player_name
                    assert pid == main.player_id == ids[index]
                    assert visible_nickname(name) and main.player_name == identity.profile_name(profile[0]) == name
                if attempt == 0:
                    results.append(name)
                else:
                    assert name == results[index]
        finally:
            game.stop()
    assert results[0] == "旧角色甲" and results[1] == "原有名字" and results[4] == "保留A"
    assert results[2].startswith("队长") and results[3].startswith("队长")
    assert len({chosen_name(name)[1] for name in results}) == len(roles)


def run(root,res):
    identity=LocalIdentity(root/"identity.sqlite3")
    slot,key=identity.create_profile("私服队长")
    service=LocalGameService(identity,root,res,port=0)
    def start():service.start()
    start()
    try:
        assert login(service.port,"unissued-profile-ticket") is None
        with socket.create_connection(("127.0.0.1",service.port),timeout=5) as bad:
            bad.sendall(struct.pack(">H",65535))
            assert not bad.recv(1)
        with socket.create_connection(("127.0.0.1",service.port),timeout=5) as bad:
            header=pb.PacketHead(msg_id=1001,body_len=MAX_BODY+1).SerializeToString()
            bad.sendall(struct.pack(">H",len(header))+header)
            assert not bad.recv(1)
        assert decode_snappy(b"\x0a\x04ab\x1e\x02\x00")==b"ababababab"
        for invalid in (b"\x04\x01\x00", b"\x81\x80\x80\x01", b"\x02\x08abc"):
            try:decode_snappy(invalid)
            except ValueError:pass
            else:raise AssertionError("invalid snappy accepted")
        ticket=identity.issue_ticket(slot,key)
        c,info,pid=login(service.port,ticket)
        assert info.player_name=="私服队长" and info.scene_id==100
        assert login(service.port,ticket) is None
        with c:
            main,scene=join_after_intro(c)
            assert scene.data.players[0].team.char1.weapon_id==1101104
            assert len(scene.data.players)==1 and scene.data.players[0].team.char1.pos.x==2415
            # A peer sees movement immediately without sending a poll. It has its own private player.
            peer_slot,peer_key=identity.create_profile("第二队长")
            peer,peer_info,peer_pid=login(service.port,identity.issue_ticket(peer_slot,peer_key))
            assert peer_pid!=pid
            _,joined=join_after_intro(peer)
            assert {p.player_id for p in joined.data.players}=={pid,peer_pid}
            c.sendall(encode(MsgId.PlayerPingReq,pb.PlayerPingReq(client_time_ms=12345).SerializeToString(),4))
            assert next_msg(c,MsgId.PlayerPingRsp,pb.PlayerPingRsp).client_time_ms==12345
            req=pb.PlayerSceneRecordReq()
            rec=req.data.char_recorder_data_lst.add(char_id=101001)
            rec.pos.x=0;rec.pos.y=502;rec.pos.z=-741;rec.rot.y=8800
            c.sendall(encode(MsgId.PlayerSceneRecordReq,req.SerializeToString(),5))
            echo=next_msg(c,MsgId.PlayerSceneSyncDataNotice,pb.PlayerSceneSyncDataNotice)
            assert echo.data[0].data[0].char_recorder_data_lst[0].pos.z==-741
            observed=next_msg(peer,MsgId.PlayerSceneSyncDataNotice,pb.PlayerSceneSyncDataNotice)
            assert observed.data[0].player_id==pid and observed.data[0].data[0].char_recorder_data_lst[0].pos.z==-741
            peer.close()
            c.sendall(encode(MsgId.SceneSitChairReq,pb.SceneSitChairReq(chair_id=58,seat_id=2,is_sit=True).SerializeToString(),6))
            chair=next_msg(c,MsgId.SceneSitChairRsp,pb.SceneSitChairRsp)
            assert chair.status==pb.StatusCode_OK and chair.chair_id==58 and chair.player_id==pid and chair.is_sit
            # A second genuinely live connection cannot evict the first, even with a fresh valid ticket.
            assert login(service.port,identity.issue_ticket(slot,key)) is None
            c.sendall(encode(MsgId.PlayerPingReq,pb.PlayerPingReq(client_time_ms=91).SerializeToString(),7))
            assert next_msg(c,MsgId.PlayerPingRsp,pb.PlayerPingRsp).client_time_ms==91
        # Close and reconnect immediately with independent tickets; no sleeps or server restart.
        for _ in range(8):
            fresh=identity.issue_ticket(slot,key)
            reconnected,_,again=login(service.port,fresh)
            with reconnected:
                assert again==pid
                reconnected.sendall(encode(MsgId.PlayerPingReq,pb.PlayerPingReq(client_time_ms=22).SerializeToString(),8))
                assert next_msg(reconnected,MsgId.PlayerPingRsp,pb.PlayerPingRsp).client_time_ms==22
    finally:service.stop()
    with closing(sqlite3.connect(root/"game.sqlite")) as db, db:
        assert db.execute("SELECT player_name FROM players WHERE player_id=?",(pid,)).fetchone()[0]=="私服队长"
        assert db.execute("SELECT count(*) FROM private_poses").fetchone()[0]==1
        db.execute("UPDATE players SET player_name=' ' WHERE player_id=?",(pid,))
    start()
    try:
        c,info,again=login(service.port,identity.issue_ticket(slot,key),reconnect=True)
        with c:
            assert again==pid and info.player_name=="私服队长"
            main,scene=join_after_intro(c); actor=scene.data.players[0].team.char1
            assert (actor.pos.x,actor.pos.y,actor.pos.z,actor.rot.y)==(0,502,-741,8800)
    finally:service.stop()
    # A native resume ticket must work even when an older gateway omits the
    # reconnect flag. A fresh login always uses the authored plaza spawn.
    from realm_accounts import reserve_native
    with identity._write() as auth:
        auth.execute("INSERT INTO realm_accounts VALUES(?,?,x'00',x'00',32768,8,1)", ("Spawn",slot))
    start()
    try:
        grant = reserve_native(identity, {"slot": slot, "ticket": identity.issue_ticket(slot,key)})
        c,info,again=login(service.port,grant["ticket"])
        with c:
            _, scene = join(c)
            assert again==pid and info.scene_id == scene.data.scene_id == 9999
            assert scene.data.players[0].team.char1.pos.x == 2415
            c.sendall(encode(MsgId.ChangeSceneChannelReq, pb.ChangeSceneChannelReq(scene_id=2).SerializeToString(), 9))
            assert next_msg(c, MsgId.ChangeSceneChannelRsp, pb.ChangeSceneChannelRsp).scene_id == 2
            assert next_msg(c, MsgId.SceneDataNotice, pb.SceneDataNotice).data.scene_id == 2
            request = pb.PlayerSceneRecordReq()
            pose = request.data.char_recorder_data_lst.add(char_id=101001)
            pose.pos.x, pose.pos.y, pose.pos.z, pose.rot.y = 816, 380, -773, 6100
            c.sendall(encode(MsgId.PlayerSceneRecordReq, request.SerializeToString(), 10))
            next_msg(c, MsgId.PlayerSceneSyncDataNotice, pb.PlayerSceneSyncDataNotice)
        with service.connections_lock:
            assert service.connections_lock.wait_for(lambda: not service.connections, timeout=5)
        resumed = reserve_native(identity, {"slot": slot, "resume": grant["resume"]})
        c,info,_=login(service.port,resumed["ticket"])
        with c:
            _, scene = join(c)
            actor = scene.data.players[0].team.char1
            assert info.scene_id == scene.data.scene_id == 2
            assert (actor.pos.x,actor.pos.y,actor.pos.z,actor.rot.y)==(816,380,-773,6100)
            c.sendall(encode(MsgId.PlayerOfflineReq, pb.PlayerOfflineReq().SerializeToString(), 11))
            assert next_msg(c, MsgId.PlayerOfflineRsp, pb.PlayerOfflineRsp).status == pb.StatusCode_OK
        c,info,_=login(service.port,identity.issue_ticket(slot,key))
        with c:
            _, scene = join(c)
            assert info.scene_id == scene.data.scene_id == 9999
            assert scene.data.players[0].team.char1.pos.x == 2415
    finally:
        service.stop()
    with identity._write() as auth:
        auth.execute("DELETE FROM realm_accounts WHERE slot=?", (slot,))
    with closing(sqlite3.connect(root/"game.sqlite")) as db, db:
        db.execute("UPDATE players SET player_name='已有名字' WHERE player_id=?",(pid,))
    start()
    try:
        c,info,again=login(service.port,identity.issue_ticket(slot,key))
        with c:
            assert again==pid and info.player_name=="已有名字" and join_after_intro(c)[0].player_name=="已有名字"
            # Complete an actual overlapped/selector write, then stop while the
            # native input worker is idle and the client still holds its socket.
            if service.senders is not None:
                with service.scene_lock:
                    session = service.active[slot]
                    original = session.writer.socket
                    session.writer.socket = Mock(wraps=original)
                    session.writer.socket.send.side_effect = lambda frame: original.send(frame[:4])
            c.sendall(encode(MsgId.PlayerPingReq, pb.PlayerPingReq(client_time_ms=73).SerializeToString(), 23))
            assert next_msg(c, MsgId.PlayerPingRsp, pb.PlayerPingRsp).client_time_ms == 73
            if service.senders is not None:
                assert session.writer.output_socket is not None
            stopped = Thread(target=service.stop)
            stopped.start()
            stopped.join(5)
            if stopped.is_alive():
                c.close()
                stopped.join()
                raise AssertionError("Stopping an idle connection waited for the native read timeout")
    finally:service.stop()
    with patch.dict(os.environ, OF_GAME_SEND_MODE="invalid"):
        try:
            start()
        except ValueError as exc:
            assert "OF_GAME_SEND_MODE" in str(exc)
        else:
            service.stop()
            raise AssertionError("Invalid send mode accepted")
    with patch.dict(os.environ, OF_GAME_SEND_MODE="dedicated"):
        start()
        try:
            assert service.senders is None
            c, info, again = login(service.port, identity.issue_ticket(slot, key))
            with c:
                assert again == pid and info.player_name == "已有名字"
                assert join_after_intro(c)[1].data.scene_id == 9999
                c.sendall(encode(MsgId.PlayerPingReq, pb.PlayerPingReq(client_time_ms=43).SerializeToString(), 7))
                assert next_msg(c, MsgId.PlayerPingRsp, pb.PlayerPingRsp).client_time_ms == 43
        finally:
            service.stop()
    historical_names(root / "historical-names", res)
    print("PASS: native private ticket/name/login/main-data at guide 100, plaza 9999, ping, pose, sit, restart; blank fixed, existing name preserved.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",required=True,type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:run(Path(tmp),args.resources)

