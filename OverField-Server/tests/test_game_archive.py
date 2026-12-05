"""Real loopback TCP checks for realm-local preferences on fresh and pre-update databases."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from private_archive import FUNCTION_GUIDES, GUIDE_SHOWN
from test_game_realm import join, login
from utils import db


def request(client, msg_id, response_id, payload, cls, seq):
    client.sendall(encode(msg_id, payload.SerializeToString(), seq))
    for _ in range(192):
        header, data = receive(client)
        if header.msg_id == response_id:
            assert header.packet_id == seq
            return cls.FromString(data)
    raise AssertionError("Archive command failed to answer")


def get(client, key):
    return request(client, MsgId.GetArchiveInfoReq, MsgId.GetArchiveInfoRsp,
                   pb.GetArchiveInfoReq(key=key), pb.GetArchiveInfoRsp, 30)


def put(client, key, value):
    return request(client, MsgId.SetArchiveInfoReq, MsgId.SetArchiveInfoRsp,
                   pb.SetArchiveInfoReq(key=key, value=value), pb.SetArchiveInfoRsp, 31)


def check_freeze_after_read(host, session, client):
    ready, proceed = Event(), Event()
    read = host._read_archive
    def pause(*args):
        response = read(*args)
        assert response is not None
        ready.set()
        assert proceed.wait(5)
        return response

    with patch.object(host, "_read_archive", pause), ThreadPoolExecutor(1) as thread:
        pending = thread.submit(get, client, "ButtonModeState")
        try:
            assert ready.wait(5)
            with host.lock:
                session.action_challenge = True
            proceed.set()
            blocked = pending.result(timeout=5)
            assert blocked.status == pb.StatusCode_PLAYER_OPERATION_LOCKED and not blocked.value
        finally:
            proceed.set()
            with host.lock:
                session.action_challenge = False


def run(root, resources):
    ident = LocalIdentity(root / "identity.sqlite3")
    first = ident.create_profile("甲队长")
    second = ident.create_profile("乙队长")
    server = LocalGameService(ident, root, resources, port=0)

    def enter(profile):
        client, player, _ = login(server.port, ident.issue_ticket(*profile))
        main, scene = join(client)
        assert player.scene_id == main.scene_id == scene.data.scene_id
        return client

    # An existing 1.1.12 player can already have a game database, scene and name when upgraded.
    server.start()
    try:
        with enter(first):
            pass
    finally:
        server.stop()
    with closing(sqlite3.connect(root / "game.sqlite")) as disk:
        assert disk.execute("SELECT count(*) FROM players").fetchone()[0] > 0
        assert disk.execute("SELECT count(*) FROM sqlite_master WHERE name='private_archive'").fetchone()[0] == 0
        pid, = disk.execute("SELECT player_id FROM players ORDER BY player_id LIMIT 1").fetchone()
        with disk:
            disk.execute("INSERT INTO player_kv VALUES(?,'archive','BeginnerGuideKey',?)",
                         (pid, b"1001,2;1002,1"))
            disk.execute("INSERT INTO player_kv VALUES(?,'archive',?,?)",
                         (pid, "引导图片_引导界面-点击徽章能力按钮", GUIDE_SHOWN.encode()))

    photo = "引导图片_引导界面-拍照引导一"
    photo_later = "引导图片_引导界面-拍照引导三"
    activate = "引导图片_引导界面-点击二段跳激活"
    jump = "引导图片_引导界面-点击二段跳跃按钮"
    old_ability = "引导图片_引导界面-点击徽章能力按钮"
    other_guide = "引导图片_引导界面-点击队伍按钮"
    server.start()
    try:
        with enter(first) as a, enter(second) as b:
            assert get(a, "BlessingTreeTutotal").value == "1"
            imported = get(a, "BeginnerGuideKey")
            assert (imported.status, imported.key, imported.value) == (pb.StatusCode_OK, "BeginnerGuideKey", "1001,2;1002,1")
            assert get(b, "BeginnerGuideKey").value == ""
            cleared = put(a, "BeginnerGuideKey", "")
            assert (cleared.status, cleared.value) == (pb.StatusCode_OK, "1001,2;")
            assert get(a, "BeginnerGuideKey").value == "1001,2;"
            assert get(a, "ButtonModeState").value == ""
            stored = put(a, "ButtonModeState", "手动")
            assert (stored.status, stored.key, stored.value) == (pb.StatusCode_OK, "ButtonModeState", "手动")
            assert get(a, "ButtonModeState").value == "手动"
            assert get(b, "ButtonModeState").value == ""
            assert put(b, "ButtonModeState", "自动").status == pb.StatusCode_OK
            # Read while the gameplay writer is busy. Only committed values may
            # be visible, including when the pending writer changes a legacy key.
            with server.storage_lock:
                try:
                    db.conn.execute("UPDATE private_archive SET value='pending' WHERE player_id=? AND key='ButtonModeState'", (pid,))
                    db.conn.execute("INSERT INTO player_kv VALUES(?,'archive','legacy-only',?)", (pid, b"pending"))
                    assert get(a, "ButtonModeState").value == "手动"
                    assert get(a, "legacy-only").value == ""
                finally:
                    db.conn.rollback()
            with server.storage_lock, db.conn:
                db.conn.execute("INSERT INTO player_kv VALUES(?,'archive','legacy-only',?)", (pid, b"committed"))
            assert get(a, "legacy-only").value == "committed"
            check_freeze_after_read(server, server.active[first[0]], a)
            with ExitStack() as occupied:
                for _ in range(4):
                    assert occupied.enter_context(server.readers.borrow()) is not None
                # With every reader taken, the normal writer connection remains usable.
                assert get(a, "ButtonModeState").value == "手动"
            assert put(a, "BlessingTreeTutotal", "").status == pb.StatusCode_OK
            assert get(a, "BlessingTreeTutotal").value == ""
            assert put(a, "ButtonModeState", "a" * 32769).status == pb.StatusCode_FAIL
            assert get(a, "ButtonModeState").value == "手动"
            with server.storage_lock, db.conn:
                for chapter_id, reward in ((10000, 1000001), (10001, 1000101)):
                    chapter = pb.Chapter(chapter_id=chapter_id, rewarded_story_ids=[reward])
                    db.set_chapter(pid, chapter_id, chapter.SerializeToString())
            assert get(a, "BeginnerGuideKey").value == "1001,2,1003;"
            stale = put(a, "BeginnerGuideKey", "1001;1001,1002,1003,1004")
            assert (stale.status, stale.value) == (pb.StatusCode_OK, "1001,2,1003;1002,1004")
            assert get(a, "BeginnerGuideKey").value == stale.value
            assert get(b, "BeginnerGuideKey").value == ""
            assert all(get(b, key).value == "" for key in FUNCTION_GUIDES)
            assert put(a, photo, GUIDE_SHOWN).value == GUIDE_SHOWN
            assert put(a, photo, "").value == get(a, photo).value == GUIDE_SHOWN
            assert get(b, photo).value == ""
            assert put(a, other_guide, GUIDE_SHOWN).value == GUIDE_SHOWN
            assert put(a, other_guide, "").value == get(a, other_guide).value == ""
            with server.storage_lock, db.conn:
                # A modern blank row used to hide an imported nonempty marker.
                db.conn.execute("INSERT INTO private_archive VALUES(?,?,?)", (pid, old_ability, ""))
                db.conn.execute("INSERT INTO realm_photo_quotas(player,used) VALUES(?,1)", (pid,))
                quest = pb.Quest(quest_id=100032, status=pb.QuestStatus_InProgress)
                db.set_quest(pid, 100032, quest.SerializeToString())
            assert get(a, old_ability).value == GUIDE_SHOWN
            assert get(a, photo_later).value == GUIDE_SHOWN
            assert get(a, activate).value == ""
            with server.storage_lock, db.conn:
                quest.status = pb.QuestStatus_Finish
                db.set_quest(pid, 100032, quest.SerializeToString())
            assert get(a, activate).value == GUIDE_SHOWN
            assert get(a, jump).value == ""
    finally:
        server.stop()

    server.start()
    try:
        with enter(first) as a, enter(second) as b:
            assert get(a, "ButtonModeState").value == "手动"
            assert get(b, "ButtonModeState").value == "自动"
            assert get(a, "BlessingTreeTutotal").value == ""
            assert get(b, "BlessingTreeTutotal").value == "1"
            assert get(a, "BeginnerGuideKey").value == "1001,2,1003;1002,1004"
            assert all(get(a, key).value == GUIDE_SHOWN for key in (photo, photo_later, activate, old_ability))
            assert all(get(b, key).value == "" for key in FUNCTION_GUIDES)
    finally:
        server.stop()
    # In the native client a verified reconnect can ask for archive settings before PlayerLogin.
    import socket
    server.start()
    try:
        for profile, expected in ((first, "手动"), (second, "自动")):
            with socket.create_connection(("127.0.0.1",server.port),timeout=5) as c:
                token = ident.issue_ticket(*profile)
                verify = pb.VerifyLoginTokenReq(login_token=token)
                c.sendall(encode(MsgId.VerifyLoginTokenReq, verify.SerializeToString(),1))
                h,b=receive(c)
                assert h.msg_id==MsgId.VerifyLoginTokenRsp and pb.VerifyLoginTokenRsp.FromString(b).status==pb.StatusCode_OK
                with server.storage_lock:
                    assert get(c,"ButtonModeState").value==expected
                    assert get(c, "BeginnerGuideKey").value == (
                        "1001,2,1003;1002,1004" if profile == first else "")
                    assert get(c, photo).value == (GUIDE_SHOWN if profile == first else "")
                    assert get(c, activate).value == (GUIDE_SHOWN if profile == first else "")
                assert get(c,"unused-key").value==""
                c.sendall(encode(MsgId.PlayerLoginReq,b"",2))
                h,b=receive(c)
                assert h.msg_id==MsgId.PlayerLoginRsp and pb.PlayerLoginRsp.FromString(b).status==pb.StatusCode_OK
                main,_=join(c)
                assert main.player_name
        with socket.create_connection(("127.0.0.1",server.port),timeout=5) as c:
            verify=pb.VerifyLoginTokenReq(login_token=ident.issue_ticket(*first))
            c.sendall(encode(MsgId.VerifyLoginTokenReq,verify.SerializeToString(),1))
            assert receive(c)[0].msg_id==MsgId.VerifyLoginTokenRsp
            c.sendall(encode(MsgId.SetArchiveInfoReq,pb.SetArchiveInfoReq(key="ButtonModeState",value="bad").SerializeToString(),2))
            assert not c.recv(1)
        with enter(first) as a:
            assert get(a,"ButtonModeState").value=="手动"
    finally:
        server.stop()
    print("PASS private archive read/write, chapter and functional guide recovery, pre-login access, reconnect and isolation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        run(Path(temp), args.resources)
