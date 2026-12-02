"""A remote password account plays its own role over an authenticated private game transport."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing,contextmanager
from dataclasses import replace
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from local_game_service import LocalGameService,pb,MsgId
from local_identity import LocalIdentity
from local_game_wire import encode,receive
from remote_password import RemotePassword
from test_game_realm import join
from test_native_gacha import call
from test_private_profiles import request
from test_remote_realm import free_ports,ObservedSocket


def resume_lifetime(database):
    import hashlib
    from realm_accounts import AccountError, RESUME_GRACE, RESUME_TTL, end_native_session, initialize, login, register, reserve_native
    # A write whose commit is unknown, mismatched scene, or missing frame beyond the
    # bounded window must never be acknowledged to a reconnecting Unity client.
    from native_recovery import NativeRecovery
    history=NativeRecovery()
    history.entered(pb.SceneData(scene_id=100,channel_id=1))
    retry=pb.PlayerLoginReq(is_reconnect=True,client_seq_id=12,server_seq_id=0)
    change=pb.PacketHead(packet_id=21,seq_id=12,msg_id=MsgId.ChangeSignReq)
    history.received(change)
    history.forwarding(change,MsgId.ChangeSignRsp)
    assert history.resume(retry,100,1) is None
    history.confirmed(pb.PacketHead(packet_id=21,msg_id=MsgId.ChangeSignRsp))
    assert history.resume(retry,100,2) is None
    assert history.resume(retry,100,1)==(12,0,())
    for n in range(1,NativeRecovery.LIMIT+2):
        history.remember(n,b"frame")
    assert history.resume(retry,100,1) is None
    retry.server_seq_id=1
    assert len(history.resume(retry,100,1)[2])==NativeRecovery.LIMIT
    retry.server_seq_id=NativeRecovery.LIMIT+4
    assert history.resume(retry,100,1) is None
    now=[1000]
    identity=LocalIdentity(database,clock=lambda:now[0])
    initialize(identity)
    creds={"username":"resume-fixture","password":"password-for-synthetic-resume"}
    initial=register(identity,{**creds,"nickname":"断线测试"},False)
    slot=initial["slot"]
    from realm_accounts import FIRST_LAUNCH_TTL,change_password
    from local_identity import InvalidTicket
    def prepare():
        password_ticket=login(identity,creds)["ticket"]
        reply=reserve_native(identity,{"slot":slot,"prepare":password_ticket})
        assert reply["expires_in"]==FIRST_LAUNCH_TTL and "ticket" not in reply and "resume" not in reply
        denied(lambda:reserve_native(identity,{"slot":slot,"prepare":password_ticket}))
        return reply["pending"]
    def activate(pending,player=slot):
        return reserve_native(identity,{"slot":player,"pending":pending})
    def start(receipt):
        return reserve_native(identity,{"slot":slot,"ticket":receipt["ticket"]})
    def resume(session,target=slot):
        return reserve_native(identity,{"slot":target,"resume":session["resume"]})
    def lose(session):
        assert identity.resolve_ticket(session["ticket"])==slot
        end_native_session(identity,slot,hashlib.sha256(session["ticket"].encode()).digest(),logout=False)
    def denied(action):
        try:action()
        except AccountError as error:
            assert error.status==401
        else:raise AssertionError("Expected rejected private resume credential")
    first=start(initial)
    lose(first)
    denied(lambda:resume(first,"ofp_"+"f"*32))
    now[0]+=10*60
    recovered=resume(first)
    denied(lambda:resume(first))
    lose(recovered)
    now[0]+=RESUME_GRACE
    denied(lambda:resume(recovered))
    a=start(login(identity,creds))
    assert identity.resolve_ticket(a["ticket"])==slot
    now[0]+=RESUME_TTL-1
    # This game stayed online beyond its original one-use ticket's lifetime.
    end_native_session(identity,slot,hashlib.sha256(a["ticket"].encode()).digest(),logout=False)
    b=resume(a)
    now[0]+=1
    lose(b)
    denied(lambda:resume(b))
    previous=start(login(identity,creds))
    lose(previous)
    new=start(login(identity,creds))
    denied(lambda:resume(previous))
    lose(new)
    with identity._write() as db:
        row=db.execute("SELECT digest FROM realm_native_resume WHERE slot=?",(slot,)).fetchone()
        assert row[0]==hashlib.sha256(new["resume"].encode()).digest()
    change_password(identity,{**creds,"new_password":"rotated-synthetic-password"})
    creds["password"]="rotated-synthetic-password"
    denied(lambda:resume(new))

    pending=prepare()
    denied(lambda:activate(pending,"ofp_"+"f"*32))
    try:identity.resolve_ticket(pending)
    except InvalidTicket:pass
    else:raise AssertionError("A waiting receipt authenticated a gameplay connection")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT digest FROM realm_first_launches WHERE slot=?",(slot,)).fetchone()==(hashlib.sha256(pending.encode()).digest(),)
    now[0]+=FIRST_LAUNCH_TTL-1
    def race(_):
        try:return activate(pending)
        except AccountError as error:
            assert error.status==401
            return None
    with ThreadPoolExecutor(max_workers=2) as threads:
        winners=[win for win in threads.map(race,range(2)) if win]
    assert len(winners)==1 and winners[0]["expires_in"]==300
    assert identity.resolve_ticket(winners[0]["ticket"])==slot
    old=prepare()
    current=prepare()
    denied(lambda:activate(old))
    now[0]+=FIRST_LAUNCH_TTL
    denied(lambda:activate(current))
    revoked=prepare()
    change_password(identity,{**creds,"new_password":"new-synthetic-password"})
    denied(lambda:activate(revoked))

    # The front socket can reconnect just before the realm finishes saving the lost connection.
    from remote_password import RemoteLogin, SessionStillClosing
    proxy=RemotePassword(None,None,0,0)
    fixture=RemoteLogin(slot,"ticket",resume_token="resume")
    import json
    from unittest.mock import MagicMock
    legacy=RemotePassword(None,MagicMock(),0,0)
    with patch("remote_password.http.client.HTTPConnection") as connection,patch.object(legacy,"reserve",return_value=fixture) as original:
        response=connection.return_value.getresponse.return_value
        response.status=200
        response.read.return_value=json.dumps({"realm":"overfield-local-v1","account_features":[]}).encode()
        old=legacy.prepare(slot,"oft_"+"a"*43)
        assert old.expires_in==300 and legacy.activate(old)==fixture
        original.assert_called_once()
    with patch.object(proxy,"_exchange",side_effect=[SessionStillClosing(),fixture]) as exchange, \
         patch("remote_password.time.sleep") as delay:
        assert proxy.resume(fixture).recovery is fixture.recovery and exchange.call_count==2
        delay.assert_called_once_with(.2)


def run(root,resources):
    resume_lifetime(root/"resume-policy.sqlite3")
    server=Path(__file__).resolve().parents[1]
    hport,gport=free_ports()
    remote=root/"remote";remote.mkdir()
    front=root/"front";front.mkdir()
    env={k:v for k,v in os.environ.items() if not k.startswith("OF_")}
    env.update(OF_ACCOUNT_REGISTRATION="open",OF_STATE=str(remote),OF_HTTP_PORT=str(hport),OF_GAME_PORT=str(gport))
    cmd=[sys.executable,"-B",str(server/"of.py")]
    proc=subprocess.Popen(cmd+["start"],env=env,cwd=server,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    seen=[]
    class Channels:
        @contextmanager
        def open(self,port):
            assert port in (hport,gport)
            with socket.create_connection(("127.0.0.1",port),timeout=5) as sock:
                yield ObservedSocket(sock,seen)
    def submit(k,fields):
        return request(hport,"POST","/local/v1/accounts/"+k,fields)
    try:
        for n in range(80):
            try:
                if request(hport,"GET","/healthz")[0]==200:break
            except OSError:
                time.sleep(.1)
        local=LocalIdentity(front/"identity.sqlite3")
        proxy=RemotePassword(local,Channels(),hport,gport)
        game=LocalGameService(local,front,resources,port=0)
        class Seat:
            def requires_channel_verification(self):
                return True
            def claim(self,sock):
                assert self.grant is not None
                grant=self.grant;self.grant=None
                return grant
        class Verified:
            def verify_channel(self,uid,lic,peer):
                if (uid,lic,peer)!=("development-uid","development-proof","127.0.0.1"):raise ValueError("Unexpected credential in test")
        seats=Seat()
        game.remote_password=proxy
        game.online_identity=Verified()
        game.native_accounts=seats
        game.start()
        try:
            for index in (1,2):
                payload=dict(username="account"+str(index),password="test-private-password",nickname="远端"+str(index))
                status,proof=submit("register",payload)
                assert status==201
                assert submit("launch",{"slot":"bad","ticket":proof["ticket"]})[0]==401
                preparation=proxy.prepare(proof["slot"],proof["ticket"])
                assert preparation.pending and preparation.legacy is None
                grant=proxy.activate(preparation)
                assert grant.resume_token
                assert submit("launch",{"slot":proof["slot"],"resume":grant.resume_token})[0]==409
                assert submit("launch",{"slot":proof["slot"],"ticket":proof["ticket"]})[0]==401
                assert submit("launch",{"slot":proof["slot"],"ticket":grant.ticket})[0]==401
                disconnected=Event()
                if index==1:
                    # A confirmed socket can drop before Unity sends PlayerLoginReq.
                    seats.grant=replace(grant,on_disconnect=disconnected.set)
                    with socket.create_connection(("127.0.0.1",game.port),timeout=5) as early:
                        req=pb.VerifyLoginTokenReq(sdk_uid="development-uid",login_token="development-proof")
                        early.sendall(encode(MsgId.VerifyLoginTokenReq,req.SerializeToString(),1))
                        assert pb.VerifyLoginTokenRsp.FromString(receive(early)[1]).user_id==1000000+index
                    assert disconnected.wait(4)
                    previous_grant=grant
                    grant=proxy.resume(previous_grant)
                    assert grant.slot==previous_grant.slot and grant.resume_token!=previous_grant.resume_token
                    assert submit("launch",{"slot":grant.slot,"resume":previous_grant.resume_token})[0]==401
                    disconnected.clear()
                seats.grant=replace(grant,on_disconnect=disconnected.set)
                with socket.create_connection(("127.0.0.1",game.port),timeout=5) as c:
                    c.sendall(encode(MsgId.VerifyLoginTokenReq,pb.VerifyLoginTokenReq(sdk_uid="development-uid",login_token="development-proof").SerializeToString(),1))
                    h,b=receive(c)
                    assert pb.VerifyLoginTokenRsp.FromString(b).user_id==1000000+index
                    from client_build_catalog import private_package_version
                    version = private_package_version("1"*64) if index == 1 else "unknown-player-version"
                    login = pb.PlayerLoginReq(resource_version=version, client_version="local-client-metadata")
                    begin = len(seen)
                    c.sendall(encode(MsgId.PlayerLoginReq,login.SerializeToString(),2))
                    h,b=receive(c)
                    assert pb.PlayerLoginRsp.FromString(b).player_name==payload["nickname"]
                    forwarded = pb.PlayerLoginReq(resource_version=version).SerializeToString() if index == 1 else b""
                    assert encode(MsgId.PlayerLoginReq,forwarded,2) in seen[begin:]
                    assert b"local-client-metadata" not in b"".join(seen[begin:])
                    main,scene=join(c)
                    assert main.player_name==payload["nickname"] and main.player_id==1000000+index
                    if index==1:
                        changed=call(c,"ChangeSign",12,sign="罗塔测试🌙")
                        assert changed.status==pb.StatusCode_OK and changed.sign=="罗塔测试🌙"
                        assert call(c,"ChangeSign",13,sign="development-proof").status==pb.StatusCode_BAD_REQ
                        assert call(c,"ChangeSign",14,sign="甲"*61).status==pb.StatusCode_BAD_REQ
                        profile=call(c,"OtherPlayerInfo",15,player_id=main.player_id)
                        assert profile.other_info.sign=="罗塔测试🌙"
                        change=pb.ChangeSignReq(sign="罗塔测试🌙")
                        c.sendall(encode(MsgId.ChangeSignReq,change.SerializeToString(),500,17))
                        while True:
                            mark,raw=receive(c)
                            if mark.msg_id==MsgId.ChangeSignRsp and mark.packet_id==500:
                                assert pb.ChangeSignRsp.FromString(raw).status==pb.StatusCode_OK
                                break
                        with closing(sqlite3.connect(remote/"game.sqlite")) as saved:
                            assert saved.execute("SELECT sign FROM players WHERE player_id=?", (main.player_id,)).fetchone()==("罗塔测试🌙",)
                    else:
                        assert main.sign==""
                        assert call(c,"PlayerOffline",19).status==pb.StatusCode_OK
                assert disconnected.wait(0.5 if index==2 else 4)==(index==1)
                assert seats.grant is None
                resume={"slot":proof["slot"],"resume":grant.resume_token}
                if index==2:
                    assert submit("launch",resume)[0]==401
                    continue
                for _ in range(40):
                    with closing(sqlite3.connect(remote/"identity.sqlite3")) as db:
                        row=db.execute("SELECT reconnect_until FROM realm_native_resume WHERE slot=?",(proof["slot"],)).fetchone()
                    if row and row[0]>0:break
                    time.sleep(.05)
                def reconnect():
                    try:return proxy.resume(grant)
                    except ValueError:return None
                with ThreadPoolExecutor(max_workers=2) as pool:
                    replies=list(pool.map(lambda _: reconnect(),range(2)))
                accepted=[reply for reply in replies if reply]
                assert len(accepted)==1 and accepted[0].resume_token!=grant.resume_token
                seats.grant=accepted[0]
                with socket.create_connection(("127.0.0.1",game.port),timeout=5) as again:
                    again.sendall(encode(MsgId.VerifyLoginTokenReq,pb.VerifyLoginTokenReq(sdk_uid="development-uid",login_token="development-proof").SerializeToString(),1))
                    assert pb.VerifyLoginTokenRsp.FromString(receive(again)[1]).user_id==1000000+index
                    retry=pb.PlayerLoginReq(is_reconnect=True,client_seq_id=17,server_seq_id=mark.seq_id-1)
                    again.sendall(encode(MsgId.PlayerLoginReq,retry.SerializeToString(),2))
                    login=pb.PlayerLoginRsp.FromString(receive(again)[1])
                    assert login.is_reconnect and login.reconnect_success and login.client_seq_id==17
                    assert login.player_name==payload["nickname"]
                    resent,raw=receive(again)
                    assert resent==mark and pb.ChangeSignRsp.FromString(raw).sign=="罗塔测试🌙"
                    from test_game_realm import next_msg
                    resumed=next_msg(again,MsgId.PlayerMainDataRsp,pb.PlayerMainDataRsp)
                    scene=next_msg(again,MsgId.SceneDataNotice,pb.SceneDataNotice)
                    assert scene.data.scene_id==main.scene_id and resumed.channel_id==main.channel_id
                    assert resumed.player_id==1000000+index and resumed.sign=="罗塔测试🌙"
                    assert call(again,"ChangeSign",16,sign="").status==pb.StatusCode_OK
                    assert call(again,"OtherPlayerInfo",17,player_id=resumed.player_id).other_info.sign==""
                    assert call(again,"PlayerOffline",20).status==pb.StatusCode_OK
                assert submit("launch",{"slot":proof["slot"],"resume":accepted[0].resume_token})[0]==401
            with closing(sqlite3.connect(front/"game.sqlite")) as db:
                assert not db.execute("SELECT player_id FROM private_slots").fetchall()
            assert all(key not in b"".join(seen) for key in (b"development-uid",b"development-proof",b"test-private-password"))
        finally:game.stop()
    finally:
        if proc.poll() is None:
            subprocess.run(cmd+["stop"],env=env,cwd=server,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            try:proc.wait(8)
            except subprocess.TimeoutExpired:proc.terminate();proc.wait()
    print("PASS native account login, same-role reconnect, single-use rotation, logout, expiry, revocation and channel privacy.")
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as tmp:run(Path(tmp),p.parse_args().resources)
