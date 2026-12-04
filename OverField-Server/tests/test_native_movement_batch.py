"""Exercise movement batching, native scene visibility and recovery over loopback TCP."""
import argparse
import json
from contextlib import ExitStack, closing
from pathlib import Path
import socket
import sqlite3
import struct
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, Session, pb
from local_game_wire import MAX_BODY, broadcast_frames, encode, receive
from local_identity import LocalIdentity
from test_game_realm import join_after_intro, login, next_msg
from test_observed_initialization import call
from utils import db


def movement(sock, *, char_id=101001, pos=None, rot=None):
    req = pb.PlayerSceneRecordReq()
    actor = req.data.char_recorder_data_lst.add(char_id=char_id)
    if pos is not None:
        actor.pos.x = pos
    if rot is not None:
        actor.rot.y = rot
    sock.sendall(encode(MsgId.PlayerSceneRecordReq, req.SerializeToString(), 11))


def fence(sock, removals=None):
    """An ordered ping ends the list of broadcasts already queued for this client."""
    sock.sendall(encode(MsgId.PlayerPingReq, pb.PlayerPingReq(client_time_ms=123).SerializeToString(), 12))
    records, actions = [], []
    while True:
        head, body = receive(sock)
        if head.msg_id == MsgId.PlayerPingRsp and head.packet_id == 12:
            return records, actions
        if removals is not None and head.msg_id == MsgId.SceneGardenFurnitureRemoveNotice:
            removals.append(pb.SceneGardenFurnitureRemoveNotice.FromString(body).furniture_id)
        if head.msg_id == MsgId.PlayerSceneSyncDataNotice:
            for player in pb.PlayerSceneSyncDataNotice.FromString(body).data:
                records.extend((player.player_id, rec) for rec in player.data)
        if head.msg_id == MsgId.ServerSceneSyncDataNotice:
            for player in pb.ServerSceneSyncDataNotice.FromString(body).data:
                actions.extend((player.player_id, act.action_type) for act in player.server_data)


def check_periodic_checkpoint(host, actor, observer, uid, stored):
    def expect_movement(x):
        for sock in (actor, observer):
            notice = next_msg(sock, MsgId.PlayerSceneSyncDataNotice, pb.PlayerSceneSyncDataNotice)
            record, = notice.data
            assert record.player_id == uid and record.data[0].char_recorder_data_lst[0].pos.x == x

    for fail, start in ((False, 71), (True, 81)):
        writing, resume = Event(), Event()
        def pause():
            writing.set()
            assert resume.wait(5)
            return int(fail)

        movement(actor, pos=start)
        expect_movement(start)
        previous = stored(uid)
        with host.lock:
            db.conn.create_function("pause_checkpoint", 0, pause)
            db.conn.execute("""CREATE TEMP TRIGGER pause_pose BEFORE INSERT ON private_poses
                WHEN pause_checkpoint() BEGIN SELECT RAISE(ABORT,'checkpoint test'); END""")
            host.next_pose_flush = 0
        try:
            assert writing.wait(5)
            movement(actor, pos=start+1)
            expect_movement(start+1)
            assert stored(uid) == previous
        finally:
            resume.set()
        with host.lock:
            db.conn.execute("DROP TRIGGER pause_pose")
            assert stored(uid) == (previous if fail else (start, 82))
            host._flush_poses()
        assert stored(uid) == (start+1, 82)


def check_fanout():
    channel = (9999, 1)
    host = SimpleNamespace(scene_members={}, pending_publish=set())
    notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
    message_id = MsgId.PlayerSceneSyncDataNotice
    body = notice.SerializeToString()
    starts = (1, 127, 16384, 0xffffffff, 127)
    with ExitStack() as stack:
        peers = []
        for i, start in enumerate(starts):
            sock = stack.enter_context(socket.socket())
            peer = Session(sock, str(i), i + 1, str(i))
            peer.sequence = start
            peer.pending_publish = host.pending_publish
            peers.append(peer)
        host.scene_members[channel] = set(peers)
        def stage():
            LocalGameService._broadcast_scene(host, channel, message_id, notice)
        stage()
        assert peers[1].responses[0] is peers[-1].responses[0]
        for peer, start in zip(peers, starts):
            assert peer.responses == [encode(message_id, body, 0, start)]
            assert peer.outbox.empty() and peer.outstanding == 0
        LocalGameService._discard_pending(host)
        assert [p.sequence for p in peers] == list(starts) and not host.pending_publish
        assert all(not p.responses and p.outbox.empty() for p in peers)
        stage()
        stage()
        LocalGameService._publish_pending(host)
        for peer, start in zip(peers, starts):
            next_seq = 1 if start == 0xffffffff else start + 1
            sent = [peer.outbox.get_nowait(), peer.outbox.get_nowait()]
            assert sent == [encode(message_id, body, 0, n) for n in (start, next_seq)]
            assert peer.outstanding == sum(map(len, sent))
        slow = peers[-1]
        bytes_before_rejection = slow.outstanding
        for _ in range(slow.outbox.maxsize):
            slow.outbox.put_nowait(b"queued")
        stage()
        LocalGameService._publish_pending(host)
        assert not slow.running and all(p.running and p.outbox.qsize() == 1 for p in peers[:-1])
        assert slow.outstanding == bytes_before_rejection
        oversized = bytes(MAX_BODY + 1)
        with TestCase().assertRaisesRegex(ValueError, "response too large"):
            peers[0].send(message_id, oversized, 0, is_bin=True, broadcast=broadcast_frames(message_id, oversized))
        peers[0].responses = [b"group"] * 512
        with TestCase().assertRaisesRegex(ValueError, "too many responses"):
            peers[0].send(message_id, oversized, 0, is_bin=True, broadcast=broadcast_frames(message_id, oversized))



def check_mixed_roster_fanout():
    channel = (9999, 1)
    message_id = MsgId.PlayerSceneSyncDataNotice
    notice = pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
    actor = notice.data.add(player_id=99).data.add().char_recorder_data_lst.add(char_id=102003)
    actor.pos.x = 7
    modern = notice.SerializeToString()
    actor.char_id = 102001
    legacy = notice.SerializeToString()
    actor.char_id = 102003
    with ExitStack() as stack:
        peers = [Session(stack.enter_context(socket.socket()), str(i), i + 1, str(i)) for i in range(8)]
        host = SimpleNamespace(scene_members={channel: set(peers)}, pending_publish=set())
        for i, peer in enumerate(peers):
            peer.restored_roster = bool(i % 2)
            peer.sequence = 0xffffffff
            peer.pending_publish = host.pending_publish
        peers[-1].running = False
        def broadcast(**options):
            return LocalGameService._broadcast_scene(host, channel, message_id, notice, wire_ready=True, **options)
        prepared = dict(broadcast(prepare_movement=True))
        assert set(prepared) == set(peers[:-1])
        assert prepared[peers[0]] is prepared[peers[2]] and prepared[peers[1]] is prepared[peers[3]]
        for peer, frame in prepared.items():
            assert frame == encode(message_id, modern if peer.restored_roster else legacy, 0, peer.sequence)
            assert not peer.responses and peer.sequence == 0xffffffff and peer.outbox.empty()
        # A previously staged reply must keep FIFO and rollback for both client versions.
        peers[0].send(MsgId.ChangeSignRsp, pb.ChangeSignRsp(), 7)
        assert broadcast(prepare_movement=True) is None
        assert len(peers[0].responses) == 2 and peers[0].responses[-1] == encode(message_id, legacy, 0, 1)
        assert peers[2].responses[0] is peers[4].responses[0]
        assert all(peer.responses[-1] == prepared[peer] for peer in peers[1:-1])
        LocalGameService._discard_pending(host)
        assert all(not peer.responses and peer.sequence == 0xffffffff for peer in peers)
        peers[0].mp_room_team = peers[1].mp_room_team = 3
        assert broadcast(prepare_movement=True, room_team=3, exclude=peers[0]) is None
        assert host.pending_publish == {peers[1]}
        assert peers[1].responses == [prepared[peers[1]]]


def run(root, resources):
    check_fanout()
    check_mixed_roster_fanout()
    identity = LocalIdentity(root / "identity.sqlite3")
    host = LocalGameService(identity, root, resources, port=0)
    # One explicit idle tick below exercises the normal accept-loop checkpoint.
    host.pose_flush_interval = 3600
    profiles = [identity.create_profile(name) for name in ("姿态甲", "姿态乙", "姿态丙")]

    def connect(profile, *, reconnect=False):
        sock, _, uid = login(host.port, identity.issue_ticket(*profile), reconnect=reconnect)
        _, view = join_after_intro(sock)
        return sock, uid, view

    def switch(sock, channel):
        assert call(sock, "ChangeSceneChannel", scene_id=9999, channel_label=channel).status == pb.StatusCode_OK
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice)

    def stored(uid, instance=False):
        sql = ("SELECT pos,rot FROM private_dungeon_poses WHERE player=? AND dungeon=11101"
               if instance else "SELECT pos,rot FROM private_poses WHERE player_id=? AND scene=9999")
        with closing(sqlite3.connect(root / "game.sqlite")) as reader:
            row = reader.execute(sql, (uid,)).fetchone()
        if row is not None:
            return pb.Vector3.FromString(row[0]).x, pb.Vector3.FromString(row[1]).y

    check = TestCase()
    host.start()
    try:
        with ExitStack() as sockets:
            a, uid, _ = connect(profiles[0])
            b, bid, _ = connect(profiles[1])
            c, _, _ = connect(profiles[2])
            for sock in (a, b, c):
                sockets.enter_context(sock)
            with host.lock:
                member = host.active[profiles[0][0]]
                sequence = member.sequence
                with patch("local_game_service.encode", side_effect=ValueError("invalid frame")), check.assertRaises(ValueError):
                    member.send(MsgId.PlayerPingRsp, pb.PlayerPingRsp(), 1)
                assert member.sequence == sequence and not member.responses and not host.pending_publish
            switch(c, 2)
            for sock in (a, b, c):
                fence(sock)
            for x in range(1, 41):
                movement(a, pos=x)
            movement(a, rot=82)
            movement(a, char_id=999999, pos=999999)
            records, _ = fence(a)
            assert len(records) == 42 and all(player == uid for player, _ in records)
            assert fence(b)[0] == records and not fence(c)[0]
            assert stored(uid) is None
            # A failed disk checkpoint must leave the most recent frame available to retry.
            with host.lock:
                # A scene refresh may replace the live actor between the network
                # event and a checkpoint. Save the last accepted movement.
                live = member.scene_player.team.char1
                live.pos.x, live.rot.y = -9876, -9877
                db.conn.execute("CREATE TEMP TRIGGER fail_pose BEFORE INSERT ON private_poses BEGIN SELECT RAISE(ABORT,'test'); END")
                try:
                    host._flush_poses()
                except sqlite3.IntegrityError:
                    pass
                else:
                    raise AssertionError("checkpoint unexpectedly succeeded")
                db.conn.execute("DROP TRIGGER fail_pose")
                host.next_pose_flush = 0
            deadline = time.monotonic() + 5
            while stored(uid) is None and time.monotonic() < deadline:
                time.sleep(0.02)
            assert stored(uid) == (40, 82)
            with host.lock:
                live.pos.x, live.rot.y = 40, 82

            check_periodic_checkpoint(host, a, b, uid, stored)
            movement(a, pos=41)
            switch(a, 2)
            assert stored(uid) == (41, 82)
            movement(a, rot=83)
            assert len(fence(a)[0]) == 1 and len(fence(c)[0]) == 1
            # b received frame 41 in the old channel only.
            assert len(fence(b)[0]) == 1
            assert call(a, "DungeonEnter", dungeon_id=11101, char1=101001).status == pb.StatusCode_OK
            assert stored(uid) == (41, 83)
            spawn = stored(uid, instance=True)
            movement(a, pos=-5000)
            movement(a, rot=7777)
            assert len(fence(a)[0]) == 2 and not fence(c)[0]
            assert stored(uid, instance=True) == spawn
            assert call(a, "DungeonExit").status == pb.StatusCode_OK
            back = next_msg(a, MsgId.SceneDataNotice, pb.SceneDataNotice)
            lead = next(p for p in back.data.players if p.player_id == uid).team.char1
            assert (lead.pos.x, lead.rot.y) == (41, 83)
            assert stored(uid, instance=True) == (-5000, 7777)
            movement(a, pos=42)
            assert len(fence(a)[0]) == 1 and len(fence(c)[0]) == 1 and not fence(b)[0]

            # Simulate an exception after indexing and queuing a channel switch, before commit.
            # Other clients must see neither the rolled-back enter nor any partial replies.
            drain = host._drain_scene_events
            def reject_switch():
                drain()
                raise sqlite3.OperationalError("simulated failed commit")

            with patch.object(host, "_drain_scene_events", reject_switch):
                req = pb.ChangeSceneChannelReq(scene_id=9999, channel_label=2)
                b.sendall(encode(MsgId.ChangeSceneChannelReq, req.SerializeToString(), 31))
                with host.slot_available:
                    assert host.slot_available.wait_for(lambda: profiles[1][0] not in host.active, timeout=5)
            assert (bid, pb.SceneActionType_ENTER) not in fence(c)[1]
            assert (bid, pb.SceneActionType_ENTER) not in fence(a)[1]
            with host.lock:
                assert not host.pending_publish
                assert not any(p.player_id == bid for group in host.scene_members.values() for p in group)
            b2, uid2, initial = connect(profiles[1], reconnect=True)
            sockets.enter_context(b2)
            assert bid == uid2 and initial.data.channel_label == 1

            # Roll back a real furniture removal and fail the final pose write during TCP reset.
            import private_channels
            template = json.loads((resources/"data/PlazaMusic.json").read_bytes())["instruments"][0]
            placed = call(a, "PlaceFurniture", furniture_item_id=template, pos={"x":1}, rot={"y":2}, layer_num=1)
            fid = placed.furniture_details_info.furniture_id
            assert placed.status == pb.StatusCode_OK and fid
            fence(c)
            reclaim = private_channels.reclaim
            def reject_reclaim(*args, **kwargs):
                reclaim(*args, **kwargs)
                raise sqlite3.OperationalError("failed reclaim")

            with host.lock:
                db.conn.execute("CREATE TEMP TRIGGER fail_exit BEFORE INSERT ON private_poses BEGIN SELECT RAISE(ABORT,'test'); END")
            with patch.object(private_channels, "reclaim", reject_reclaim), check.assertLogs("overfield.local.game"):
                a.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                             struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0))
                a.close()
                with host.slot_available:
                    assert host.slot_available.wait_for(lambda: profiles[0][0] not in host.active, timeout=5)
            removals=[]
            assert (uid, pb.SceneActionType_LEAVE) in fence(c, removals)[1] and not removals
            with host.lock:
                assert uid in host.pending_poses and uid in host.pending_reclaims and not host.pending_publish
                db.conn.execute("DROP TRIGGER fail_exit")
            a2, uid2, saved = connect(profiles[0], reconnect=True)
            sockets.enter_context(a2)
            lead = next(p for p in saved.data.players if p.player_id == uid).team.char1
            assert uid2 == uid and (lead.pos.x, lead.rot.y) == (42, 83)
            fence(c, removals)
            assert removals == [fid]
            movement(a2, pos=43)
            movement(b2, pos=77, rot=88)
            assert len(fence(a2)[0]) == 1 and len(fence(b2)[0]) == 1
            assert stored(uid) == (42,83)
            start = time.monotonic()
            host.stop()  # Live sockets remain open until stop returns.
            assert time.monotonic() - start < 10
            assert stored(uid) == (43,83) and stored(bid) == (77,88)
            assert not host.scene_members and not host.pending_publish
        # Failed initial account commit must release its seat without exposing a phantom session.
        host.start()
        failed = identity.create_profile("入场测试")
        def deny_commit(action, name, *_):
            if action == sqlite3.SQLITE_TRANSACTION and name == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        with host.lock:
            db.conn.set_authorizer(deny_commit)
        with socket.create_connection(("127.0.0.1",host.port),timeout=3) as blocked:
            req = pb.VerifyLoginTokenReq(login_token=identity.issue_ticket(*failed))
            blocked.sendall(encode(MsgId.VerifyLoginTokenReq, req.SerializeToString(), 1))
            assert blocked.recv(1) == b""
        with host.lock:
            db.conn.set_authorizer(None)
            assert failed[0] not in host.active
            from server import scene_data
            assert not scene_data._sessions_by_player
        connected, _, _ = connect(failed)
        with connected:
            pass

        # Keep a dirty pose through permanent storage failure at shutdown, then retry on restart.
        connected, _, _ = connect(profiles[0], reconnect=True)
        with connected:
            movement(connected,pos=44)
            fence(connected)
            with host.lock:
                db.conn.execute("CREATE TEMP TRIGGER fail_stop BEFORE INSERT ON private_poses BEGIN SELECT RAISE(ABORT,'test'); END")
            with check.assertLogs("overfield.local.game"), check.assertRaises(sqlite3.IntegrityError):
                host.stop()
        assert host.listener is None and host.thread is None and db.conn is None and uid in host.pending_poses
        host.start()
        assert stored(uid) == (44,83) and uid not in host.pending_poses
    finally:
        host.stop()
    print("PASS native movement fan-out, partial poses, idle checkpoint/retry, channel and dungeon transitions, "
          "transaction rollback, reset/reconnect and graceful stop.")


def late_join(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    profiles = [identity.create_profile(name) for name in ("先到队长", "后到队长")]
    host = LocalGameService(identity, root, resources, port=0)
    pos = pb.Vector3(x=16055, y=3702, z=-4223, decimal_places=3)
    rot = pb.Vector3(x=-1, y=80, z=22, decimal_places=2)

    def connect(index, *, reconnect=False):
        sock, _, uid = login(host.port, identity.issue_ticket(*profiles[index]), reconnect=reconnect)
        _, scene = join_after_intro(sock)
        return sock, uid, scene.data

    def travel(sock, scene, channel):
        assert call(sock, "ChangeSceneChannel", scene_id=scene, channel_label=channel).status == pb.StatusCode_OK
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice).data

    def actor(scene, uid):
        matches = [p for p in scene.players if p.player_id == uid]
        assert len(matches) == 1, (uid, [p.player_id for p in scene.players])
        return matches[0]

    def has_pose(peer):
        assert peer.team.char1.pos == pos and peer.team.char1.rot == rot, (peer.team.char1.pos, peer.team.char1.rot)
        assert peer.team.char1.char_id == 101001 and peer.phone_case == 7000

    def event(sock, uid, kind):
        for _ in range(32):
            notice = next_msg(sock, MsgId.ServerSceneSyncDataNotice, pb.ServerSceneSyncDataNotice)
            for participant in notice.data:
                for action in participant.server_data:
                    if (participant.player_id, action.action_type) == (uid, kind):
                        return action
        raise AssertionError((uid, kind))

    host.start()
    try:
        with ExitStack() as stack:
            a, aid, _ = connect(0)
            stack.enter_context(a)
            sample = pb.PlayerSceneRecordReq()
            lead = sample.data.char_recorder_data_lst.add(char_id=101001)
            lead.data_lst.add(sync_type=1).pos.x = 3
            lead.data_lst.add(sync_type=1).pos.CopyFrom(pos)
            lead.data_lst.add(sync_type=1).rot.CopyFrom(rot)
            lead.data_lst.add(sync_type=2).pos.x = 7
            lead.data_lst.add(sync_type=1, is_static=True).pos.CopyFrom(pb.Vector3())
            a.sendall(encode(MsgId.PlayerSceneRecordReq, sample.SerializeToString(), 40))
            assert call(a, "ChangePhoneCase", phone_case=7000).status == pb.StatusCode_OK

            b, bid, arrival = connect(1)
            stack.enter_context(b)
            assert {p.player_id for p in arrival.players} == {aid, bid}
            has_pose(actor(arrival, aid))
            assert event(a, bid, pb.SceneActionType_ENTER).player.player_id == bid
            assert call(a, "UpdatePlayerAppearance", appearance={}).status == pb.StatusCode_OK
            has_pose(event(b, aid, pb.SceneActionType_UPDATE_APPEARANCE).player)
            movement(b, pos=361)
            fence(b)
            assert (bid, 361) in [(p, rec.char_recorder_data_lst[0].pos.x) for p, rec in fence(a)[0]]
            # The outer position wins over inner motion; rotation falls back
            # independently. Live peers must still receive the original samples.
            lead.pos.CopyFrom(pos)
            lead.data_lst[1].pos.x = 123
            a.sendall(encode(MsgId.PlayerSceneRecordReq, sample.SerializeToString(), 41))
            fence(a)
            assert (aid, sample.data) in fence(b)[0]
            idle = pb.PlayerSceneRecordReq()
            rec = idle.data.char_recorder_data_lst.add(char_id=101001)
            rec.data_lst.add(sync_type=1, is_static=True).rot.CopyFrom(pb.Vector3())
            rec.data_lst.add(sync_type=2).pos.x = 765
            a.sendall(encode(MsgId.PlayerSceneRecordReq, idle.SerializeToString(), 42))
            fence(a)
            for scene, channel in ((9999, 2), (1, 1)):
                assert [p.player_id for p in travel(b, scene, channel).players] == [bid]
                fence(a)
                movement(b, pos=501)
                fence(b)
                assert not fence(a)[0]
            back = travel(b, 9999, 1)
            assert {p.player_id for p in back.players} == {aid, bid}
            has_pose(actor(back, aid))
            assert event(a, bid, pb.SceneActionType_ENTER).player.player_id == bid
            b.close()
            event(a, bid, pb.SceneActionType_LEAVE)
            b, same, restored = connect(1, reconnect=True)
            stack.enter_context(b)
            assert bid == same and {p.player_id for p in restored.players} == {aid, bid}
            has_pose(actor(restored, aid))
            assert event(a, bid, pb.SceneActionType_ENTER).player.player_id == bid
            a.close()
            event(b, aid, pb.SceneActionType_LEAVE)
            a, same, restored = connect(0, reconnect=True)
            stack.enter_context(a)
            assert same == aid
            has_pose(actor(restored, aid))
            has_pose(event(b, aid, pb.SceneActionType_ENTER).player)
    finally:
        host.stop()
    print("PASS two-way native presence after appearance refresh, full position and orientation, "
          "movement, channel/scene isolation and reconnect.")


def loading_presence(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    observer, newcomer = [identity.create_profile(name) for name in ("加载中队长", "后进入队长")]
    host = LocalGameService(identity, root, resources, port=0)
    enter, leave = pb.SceneActionType_ENTER, pb.SceneActionType_LEAVE

    def connect(profile, *, reconnect=False):
        sock, _, uid = login(host.port, identity.issue_ticket(*profile), reconnect=reconnect)
        _, scene = join_after_intro(sock)
        return sock, uid, {p.player_id for p in scene.data.players}

    def refresh(sock, channel):
        assert call(sock, "ChangeSceneChannel", scene_id=9999, channel_label=channel).status == pb.StatusCode_OK
        return next_msg(sock, MsgId.SceneDataNotice, pb.SceneDataNotice)

    def heartbeat_retry(sock, observer_session, next_deadline):
        with host.lock:
            assert observer_session.scene_presence_ping_deadlines
            observer_session.scene_presence_ping_deadlines = (0,) + next_deadline
        # The heartbeat response precedes the asynchronous repaired presence.
        return fence(sock)[1] + fence(sock)[1]

    host.start()
    try:
        with ExitStack() as sockets:
            a, aid, snapshot = connect(observer)
            sockets.enter_context(a)
            assert snapshot == {aid}
            fence(a)
            b, bid, snapshot = connect(newcomer)
            sockets.enter_context(b)
            assert snapshot == {aid, bid}
            assert fence(a)[1] == [(bid, enter)]

            # Simulate the client discarding the immediate event during scene
            # setup. A stationary observer can recover on either heartbeat.
            observer_session = host.active[observer[0]]
            assert heartbeat_retry(a, observer_session, (float("inf"),)) == [(bid, enter)]
            movement(a, char_id=999999, pos=10)
            assert not fence(a)[1]
            assert heartbeat_retry(a, observer_session, ()) == [(bid, enter)]
            assert not fence(a)[1]

            # A valid lead recorder confirms scene readiness and fences the
            # last retry in front of subsequent movement.
            movement(a, pos=11)
            assert fence(a)[1] == [(bid, enter)]
            movement(a, pos=12)
            assert not fence(a)[1]

            assert {p.player_id for p in refresh(a, 2).data.players} == {aid}
            fence(a)
            b.close()
            with host.slot_available:
                assert host.slot_available.wait_for(lambda: newcomer[0] not in host.active, timeout=5)
            b, same, snapshot = connect(newcomer, reconnect=True)
            sockets.enter_context(b)
            assert same == bid and snapshot == {bid}
            movement(a, pos=13)
            assert not fence(a)[1]  # The other room must stay isolated.

            assert {p.player_id for p in refresh(a, 1).data.players} == {aid, bid}
            fence(a)
            b.close()
            with host.slot_available:
                assert host.slot_available.wait_for(lambda: newcomer[0] not in host.active, timeout=5)
            b, same, snapshot = connect(newcomer, reconnect=True)
            sockets.enter_context(b)
            assert same == bid and snapshot == {aid, bid}
            assert fence(a)[1] == [(bid, leave), (bid, enter)]
            movement(a, pos=14)
            assert fence(a)[1] == [(bid, leave), (bid, enter)]
            movement(a, pos=15)
            assert not fence(a)[1]

            # Moving away and back over the same connection also creates a
            # new scene entity, even though the native UID remains unchanged.
            refresh(a, 1)
            refresh(b, 2)
            refresh(b, 1)
            assert fence(a)[1] == [(bid, leave), (bid, enter)]
            movement(a, pos=16)
            assert fence(a)[1] == [(bid, leave), (bid, enter)]
    finally:
        host.stop()
    print("PASS scene presence recovery during loading, idle retries, room isolation and same-UID reentry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        run(Path(temp), args.resources)
    with TemporaryDirectory() as temp:
        late_join(Path(temp), args.resources)
    with TemporaryDirectory() as temp:
        loading_presence(Path(temp), args.resources)
