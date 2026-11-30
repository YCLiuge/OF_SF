"""Exchange a selected private account ticket inside its own authenticated SSH tunnel."""
import http.client
import ipaddress
import json
import os
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Callable

from local_identity import SLOT,TICKET
from realm_accounts import FIRST_LAUNCH_TTL,PENDING,RESUME_GRACE
from native_recovery import NativeRecovery
from remote_realm import RemoteRealm,REALM
from ssh_game_channel import SshChannels,port_value


@dataclass(frozen=True)
class RemoteLogin:
    slot:str
    ticket:str
    on_disconnect:Callable[[],None] | None=None
    resume_token:str | None=None
    recovery:NativeRecovery = field(default_factory=NativeRecovery, compare=False, repr=False)
    continued:bool = False


@dataclass(frozen=True)
class PreparedLogin:
    slot:str
    expires_in:int
    pending:str | None=None
    legacy:RemoteLogin | None=None

RESUME = re.compile(r"ofr_[A-Za-z0-9_-]{43}\Z", re.ASCII)

class SessionStillClosing(BlockingIOError):
    pass


class RemotePassword:
    def __init__(self,identity,channels,http_port,game_port):
        self.identity,self.channels=identity,channels
        self.http_port,self.game_port=http_port,game_port
        self._lock=Lock()
        self._legacy_pending={}
        self._channel_resume={}
        self._active_channel=None

    @classmethod
    def configured(cls,identity,bind):
        if os.environ.get("OF_REMOTE_ACCOUNT_NATIVE","0")!="1":
            return None
        if not ipaddress.ip_address(bind).is_loopback or os.environ.get("OF_ACCOUNT_NATIVE")!="1":
            raise ValueError("Remote native account selection requires the local private game launcher")
        http_port = port_value(os.environ.get("OF_REMOTE_HTTP_PORT", "18881"))
        game_port = port_value(os.environ.get("OF_REMOTE_GAME_PORT", "11033"))
        if os.environ.get("OF_PLAYER_REALM_TLS"):
            from player_tls_channels import PlayerTlsChannels
            channels = PlayerTlsChannels(os.environ["OF_PLAYER_REALM_TLS"], os.environ.get("OF_PLAYER_REALM_CA"),
                                         account_port=http_port, game_port=game_port)
        else:
            channels = SshChannels(os.environ.get("OF_REMOTE_SSH_TARGET", ""),os.environ.get("OF_REMOTE_SSH_PORT"),os.environ.get("OF_REMOTE_SSH_CONFIG"))
        return cls(identity, channels, http_port, game_port)

    def reserve(self,slot,ticket):
        if not isinstance(slot,str) or not SLOT.fullmatch(slot) or not isinstance(ticket,str) or not TICKET.fullmatch(ticket):
            raise ValueError("Invalid private realm ticket")
        return self._exchange(slot,{"ticket":ticket})

    def prepare(self,slot,ticket):
        if not isinstance(slot,str) or not SLOT.fullmatch(slot) or not isinstance(ticket,str) or not TICKET.fullmatch(ticket):
            raise ValueError("Invalid private realm ticket")
        # Read the capability over the same authenticated transport. Old servers keep
        # their existing five-minute reservation and never receive an unsupported form.
        with self.channels.open(self.http_port) as channel:
            conn=http.client.HTTPConnection("127.0.0.1",self.http_port,timeout=12)
            conn.sock=channel
            try:
                conn.request("GET","/local/v1/region",headers={"Connection":"close"})
                response=conn.getresponse()
                raw=response.read(4097)
                if response.status!=200 or len(raw)>4096:
                    raise ValueError("Private realm capabilities unavailable")
                region=json.loads(raw)
                if not isinstance(region,dict) or region.get("realm")!=REALM:
                    raise ValueError("Unexpected private realm capabilities")
            finally:
                conn.close()
        if "first_launch_wait_v1" in (region.get("account_features") or ()):
            return self._exchange(slot,{"prepare":ticket})
        return PreparedLogin(slot,300,legacy=self.reserve(slot,ticket))

    def activate(self,prepared):
        return prepared.legacy if prepared.legacy is not None else self._exchange(prepared.slot,{"pending":prepared.pending})

    def channel_pending(self,prepared):
        """Ensure a prepared login has a pending token usable by OFChannelLogin."""
        if prepared.pending is not None or prepared.legacy is None:
            return prepared
        token="ofh_"+secrets.token_urlsafe(32)
        with self._lock:
            now=time.monotonic()
            self._legacy_pending={k:v for k,v in self._legacy_pending.items() if v[1]>now}
            self._legacy_pending[(prepared.slot,token)]=(prepared.legacy,now+prepared.expires_in)
        return PreparedLogin(prepared.slot,prepared.expires_in,pending=token,legacy=prepared.legacy)

    def connect_ticket(self,slot,ticket):
        """Activate or resume a pending remote launch ticket supplied directly by the game client."""
        if not isinstance(slot,str) or not SLOT.fullmatch(slot) or not isinstance(ticket,str) or not PENDING.fullmatch(ticket):
            raise ValueError("Invalid private launch ticket")
        key=(slot,ticket)
        saved=legacy=None
        with self._lock:
            now=time.monotonic()
            self._legacy_pending={k:v for k,v in self._legacy_pending.items() if v[1]>now}
            self._channel_resume={k:v for k,v in self._channel_resume.items() if v[1]>now}
            if key in self._legacy_pending:
                legacy=self._legacy_pending.pop(key)[0]
            elif key in self._channel_resume:
                saved=self._channel_resume.pop(key)[0]
        if legacy is not None:
            login=legacy
        elif saved is not None:
            login=self.resume(saved)
        else:
            login=self.activate(PreparedLogin(slot,0,pending=ticket))
        if login.resume_token:
            mark=object()
            with self._lock:
                self._active_channel=mark
            def remember_disconnect(grant=login,token_key=key,session_mark=mark):
                with self._lock:
                    if self._active_channel is session_mark:
                        self._active_channel=None
                        self._channel_resume[token_key]=(grant,time.monotonic()+RESUME_GRACE)
            login=replace(login,on_disconnect=remember_disconnect)
        return self.connect(login)

    def resume(self,login):
        for delay in (0,.2,.5):
            if delay:
                time.sleep(delay)
            try:
                renewed=self._exchange(login.slot,{"resume":login.resume_token})
                return replace(renewed,recovery=login.recovery,continued=True)
            except SessionStillClosing:
                continue
            except http.client.HTTPException as failure:
                raise OSError("Private reconnect transport interrupted") from failure
        raise BlockingIOError("Previous game connection is still closing")

    def _exchange(self,slot,credential):
        with self.channels.open(self.http_port) as channel:
            conn=http.client.HTTPConnection("127.0.0.1",self.http_port,timeout=12)
            conn.sock=channel
            try:
                conn.request("POST","/local/v1/accounts/launch",json.dumps({"slot":slot,**credential}).encode(),{"Content-Type":"application/json","Connection":"close"})
                response=conn.getresponse()
                raw=response.read(4097)
                if response.status==409 and "resume" in credential:
                    raise SessionStillClosing("Previous game connection is still closing")
                if response.status in (429,502,503,504) and "resume" in credential:
                    raise BlockingIOError("Private reconnect is not ready")
                if response.status!=200 or len(raw)>4096:
                    raise ValueError("Private account reservation refused")
                data=json.loads(raw)
                if not isinstance(data,dict) or data.get("realm")!=REALM or data.get("slot")!=slot:
                    raise ValueError("Unexpected private account response")
                if "prepare" in credential:
                    pending,ttl=data.get("pending"),data.get("expires_in")
                    if not isinstance(pending,str) or not PENDING.fullmatch(pending) or type(ttl)!=int or not 1<=ttl<=FIRST_LAUNCH_TTL:
                        raise ValueError("Invalid private launch reservation")
                    return PreparedLogin(slot,ttl,pending=pending)
                fresh=data.get("ticket")
                resume=data.get("resume")
                if not isinstance(fresh,str) or not TICKET.fullmatch(fresh) or (resume is not None and (not isinstance(resume,str) or not RESUME.fullmatch(resume))):
                    raise ValueError("Unexpected private account response")
                return RemoteLogin(slot,fresh,resume_token=resume)
            finally:
                conn.close()

    @contextmanager
    def connect(self,login):
        # Each authenticated slot gets its own archive namespace and gameplay session.
        realm=RemoteRealm(self.identity,{"slot":login.slot,"profile_key":None},self.channels,self.http_port,self.game_port,None,False)
        with realm.connect(login.slot,account_ticket=login.ticket) as player:
            player.recovery=login.recovery
            player.continued=login.continued
            try:
                yield player
            finally:
                if login.on_disconnect and player.resume_needed:
                    login.on_disconnect()
