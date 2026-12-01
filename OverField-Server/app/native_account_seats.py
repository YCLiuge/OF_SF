"""Local Windows handoff between the private account launcher and its own direct Unity child."""
import ctypes
from ctypes import wintypes as w
from dataclasses import replace
from functools import partial
import http.client
import ipaddress
import os
from pathlib import Path
import socket
import struct
import threading
import time
from realm_accounts import AccountError, FIRST_LAUNCH_TTL, RESUME_GRACE, consume_first_launch, prepare_first_launch


def connection_pid(sock):
    peer_addr,peer_port=sock.getpeername()[:2]
    local_addr,local_port=sock.getsockname()[:2]
    if sock.family!=socket.AF_INET or not all(ipaddress.ip_address(addr).is_loopback for addr in (peer_addr,local_addr)):
        raise ValueError("Expected private loopback connection")
    get=ctypes.WinDLL("iphlpapi",use_last_error=True).GetExtendedTcpTable
    get.argtypes=[ctypes.c_void_p,ctypes.POINTER(w.DWORD),w.BOOL,w.ULONG,w.ULONG,w.ULONG]
    get.restype=w.DWORD
    size=w.DWORD()
    for _ in range(4):
        buffer=ctypes.create_string_buffer(size.value) if 0<size.value<=16*1024*1024 else None
        result=get(buffer,ctypes.byref(size),False,socket.AF_INET,5,0)
        if result==122:
            continue
        if result or buffer is None:
            break
        data=buffer.raw[:size.value]
        count=struct.unpack_from("<I",data)[0]
        for state,src,sport,dst,dport,pid in struct.iter_unpack("<IIIIII",data[4:4+24*count]):
            if state==5 and pid and socket.ntohs(sport)==peer_port and socket.ntohs(dport)==local_port and socket.inet_ntoa(struct.pack("<I",src))==peer_addr and socket.inet_ntoa(struct.pack("<I",dst))==local_addr:
                return pid
        break
    raise ValueError("Private client connection not found")


def process_info(pid):
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    open_process=kernel.OpenProcess
    open_process.argtypes=[w.DWORD,w.BOOL,w.DWORD]
    open_process.restype=w.HANDLE
    handle=open_process(0x1000,0,pid)
    if not handle:
        raise ValueError("Private client is not running")
    close=kernel.CloseHandle
    close.argtypes=[w.HANDLE]
    class Basic(ctypes.Structure):
        _fields_=[("reserved1",ctypes.c_void_p),("peb",ctypes.c_void_p),("reserved2",ctypes.c_void_p*2),
                  ("pid",ctypes.c_size_t),("parent",ctypes.c_size_t)]
    try:
        path=ctypes.create_unicode_buffer(32768)
        size=w.DWORD(len(path))
        image=kernel.QueryFullProcessImageNameW
        image.argtypes=[w.HANDLE,w.DWORD,w.LPWSTR,ctypes.POINTER(w.DWORD)]
        if not image(handle,0,path,ctypes.byref(size)):
            raise ValueError("Private client path unavailable")
        gettimes=kernel.GetProcessTimes
        gettimes.argtypes=[w.HANDLE]+[ctypes.POINTER(w.FILETIME)]*4
        start,end,kern,user=[w.FILETIME() for _ in range(4)]
        if not gettimes(handle,*(ctypes.byref(t) for t in (start,end,kern,user))):
            raise ValueError("Private client creation time unavailable")
        basic=Basic()
        query=ctypes.WinDLL("ntdll").NtQueryInformationProcess
        query.argtypes=[w.HANDLE,w.ULONG,ctypes.c_void_p,w.ULONG,ctypes.c_void_p]
        if query(handle,0,ctypes.byref(basic),ctypes.sizeof(basic),None)!=0:
            raise ValueError("Private launcher parent unavailable")
        return Path(path.value).resolve(), int(basic.parent), (start.dwHighDateTime<<32)|start.dwLowDateTime
    finally:
        close(handle)


class NativeAccountSeats:
    def __init__(self,identity,client):
        self.identity,self.client=identity,client
        self.lock=threading.Lock()
        self.pending={}
        self.remote=None
        self.picker=None
        self.active_session=None
        self.disconnected_owner=None
        self.reauth_owner=None
        self.resume_grant=None
        self.resume_until=0

    @classmethod
    def configured(cls,identity,bind):
        if os.environ.get("OF_ACCOUNT_NATIVE","0")!="1":
            return None
        exe=Path(os.environ.get("OF_PRIVATE_CLIENT_EXE",""))
        if os.name!="nt" or not ipaddress.ip_address(bind).is_loopback or not exe.is_absolute():
            raise ValueError("Native account binding requires the local private Windows client")
        path=exe.resolve(strict=True)
        if path.name.lower()!="launcher.exe" or not (path.parent/".of-private-client.json").is_file():
            raise ValueError("Choose the prepared private game executable")
        seats=cls(identity,path)
        from local_picker import LocalPicker
        picker=LocalPicker.configured(path.parent,os.environ.get("OF_DISPATCH_URL",""))
        if picker and picker.executable.name in ("OF_SF 登陆器.exe","OF_SF 玩家补丁.exe"):
            seats.picker=picker
        return seats

    def requires_channel_verification(self):
        try:
            build=(self.client.parent/"version").read_text(encoding="utf-8",errors="ignore").strip()
        except OSError:
            return True
        from channel_policy import TAPTAP, for_build
        channel=for_build(build)
        return channel is None or channel==TAPTAP

    def attach(self,sock,body):
        required={"ticket","pid","slot"} if self.remote else {"ticket","pid"}
        if set(body)!=required or type(body["pid"]) is not int or not 0<body["pid"]<2**32:
            raise AccountError(400,"invalid_request")
        try:
            parent=connection_pid(sock)
            pid=body["pid"]
            exe,ppid,born=process_info(pid)
            if self.client!=exe or ppid!=parent or process_info(parent)[2]>=born:
                raise ValueError("Unrelated local game")
            with self.lock:
                now=time.monotonic()
                self.pending={p:e for p,e in self.pending.items() if e[2]>now}
                if pid in self.pending or len(self.pending)>=64:
                    raise ValueError("Duplicate or busy")
                if self.remote:
                    grant=self.remote.prepare(body["slot"],body["ticket"])
                    ttl=grant.expires_in
                else:
                    grant=prepare_first_launch(self.identity,body["ticket"])["pending"]
                    ttl=FIRST_LAUNCH_TTL
                self.pending[pid]=(born,grant,now+ttl)
                self.active_session=self.disconnected_owner=None
                self.reauth_owner=None
                self.resume_grant=None
        except (ValueError,OSError):
            raise AccountError(403,"invalid_native_handoff") from None

    def claim(self,sock):
        pid=connection_pid(sock)
        exe,_,born=process_info(pid)
        owner=(pid,born)
        with self.lock:
            now=time.monotonic()
            entry=self.pending.get(pid)
            if entry and exe==self.client and born==entry[0]:
                del self.pending[pid]
                try:
                    if entry[2]<=now:
                        raise ValueError("Private launch expired; log in again")
                    if self.remote:
                        grant=self.remote.activate(entry[1])
                    else:
                        with self.identity._write() as db:
                            grant=consume_first_launch(db,entry[1],int(self.identity._clock()))
                except (ValueError,OSError,http.client.HTTPException) as error:
                    self.reauth_owner=owner
                    self._request_login(sock)
                    raise ValueError("Private launch expired or could not be confirmed; log in again") from error
            elif exe==self.client and self.reauth_owner==owner:
                self._request_login(sock)
                raise ValueError("Private session needs a fresh login")
            elif exe==self.client and self.disconnected_owner==owner:
                grant=None
                if self.resume_grant and now<self.resume_until:
                    try:
                        grant=self.remote.resume(self.resume_grant)
                    except OSError as failure:
                        raise ValueError("Private reconnect temporarily unavailable") from failure
                    except ValueError:
                        pass  # A server-expired or replaced session needs a normal login.
                self.resume_grant=None
                if grant is None:
                    if self.picker:
                        try:
                            if self.picker.enter(sock,reconnect=True):
                                self.disconnected_owner=None
                        except OSError:
                            pass
                    raise ValueError("Private session needs a fresh login")
                self.disconnected_owner=None
            else:
                raise ValueError("No matching private account launch")
            if self.remote and (self.picker or grant.resume_token):
                session=object()
                self.active_session=session
                return replace(grant,on_disconnect=partial(self._disconnected,session,owner,grant))
            return grant

    def _request_login(self,sock):
        if self.picker:
            try:
                if self.picker.enter(sock,reconnect=True):
                    self.reauth_owner=None
            except OSError:
                pass

    def _disconnected(self,session,owner,grant):
        with self.lock:
            if self.active_session is session:
                self.active_session=None
                self.disconnected_owner=owner
                self.resume_grant=grant if grant.resume_token else None
                self.resume_until=time.monotonic()+RESUME_GRACE
