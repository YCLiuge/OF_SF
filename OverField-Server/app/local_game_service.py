"""Privately hosted of-ps gameplay with distinct realm-local identity."""
import importlib
from collections import deque
from contextlib import ExitStack
from itertools import islice
import logging
from math import ceil
import os
import queue
from pathlib import Path
import socket
import socketserver
import sqlite3
import struct
import sys
from threading import Condition, Event, Lock, RLock, Thread, local
import time

UPSTREAM = Path(__file__).resolve().parent / "upstream"
sys.path.insert(0, str(UPSTREAM))

from google.protobuf.message import DecodeError
from game_performance import (
    GamePerformance, acquire as timed_acquire, timed_lock, timed_transaction, wait_for_batch,
)
from realm_database import WalReaders, open_game_database
from network.msg_id import MsgId
from proto import net_pb2 as pb
from server import notice_sync, scene_data
from utils import db, res_loader
from local_game_wire import (MAX_BODY, NO_FRAME, RealmSenders, SessionWriter, broadcast_frames,
                             buffered_input, encode, receive, receive_buffered)
import realm_rules
import realm_uids
from online_identity import OnlineIdentity
from remote_realm import RemoteRealm
from local_identity import SLOT
from state_lock import StateBusy

_log = logging.getLogger("overfield.local.game")
_runtime_owner = Lock()
_UPDATE_WARNING_SECONDS = 120
_SCENE_PRESENCE_PING_DELAYS = (3.0, 18.0)
_SCENE_PRESENCE_BATCH = 128

# These handlers affect the requester's stored data. Their network output and
# after-commit callbacks may become visible only after the SQLite commit.
_PLAYER_DATA_REQUESTS = frozenset((
    MsgId.GachaReq, MsgId.ChooseGachaReq, MsgId.GachaFullPickReq,
    MsgId.GachaListReq, MsgId.GachaRecordReq,
))
_PROFILE_WRITES = frozenset((MsgId.SetArchiveInfoReq, MsgId.ChangeHeadReq, MsgId.ChangeSignReq))
_BAG_PAGES = {MsgId.GetWeaponReq: "weapon", MsgId.GetArmorReq: "armor",
              MsgId.GetPosterReq: "poster", MsgId.GetPetReq: "pet"}


class _TransactionOutput(local):
    packets = None
    writer_wakes = None


_transaction_output = _TransactionOutput()


def _flush_wakes(senders, wakes):
    if not wakes:
        return
    wake_all = getattr(senders, "wake_all", None)
    if wake_all is not None:
        wake_all(wakes)
    else:
        for writer in wakes:
            writer.wake()


class _GameplayLock:
    """Full access always takes storage before scene. Public movement needs only scene."""
    def __init__(self, storage, scene):
        self.storage, self.scene = storage, scene
        self.profile = False

    def acquire(self):
        if self.profile:
            timed_acquire(self.storage, "storage")
        else:
            self.storage.acquire()
        try:
            if self.profile:
                timed_acquire(self.scene, "scene")
            else:
                self.scene.acquire()
        except BaseException:
            self.storage.release()
            raise
        return True

    def release(self):
        self.scene.release()
        self.storage.release()

    __enter__ = acquire

    def __exit__(self, *_):
        self.release()


class _QueuedWrite:
    def __init__(self, session, packet_id, request):
        self.session, self.packet_id, self.request = session, packet_id, request
        self.ready = None
        self.finished = False
        self.error = self.result = None


class _WriteQueues:
    """The first waiting connection commits a bounded FIFO batch without a worker or timer."""
    def __init__(self):
        self.lock = Lock()
        self.rooms = {}

    def submit(self, key, job, storage, commit):
        with self.lock:
            room = self.rooms.get(key)
            if room is None:
                self.rooms[key] = room = deque()
            else:
                job.ready = Event()
            room.append(job)
        if job.ready is not None:
            wait_for_batch(job.ready)
        if not job.finished:
            # A busy room hands leadership to its next sender after a bounded commit.
            # Keep queued jobs visible while waiting for SQLite so they can share that commit.
            batch = (job,)
            try:
                with timed_lock(storage, "storage"):
                    with self.lock:
                        batch = list(islice(room, 32))
                    commit(batch)
            except BaseException as exc:
                for member in batch:
                    member.error = exc
            finally:
                with self.lock:
                    for member in batch:
                        room.popleft()
                        member.finished = True
                        if member is not job:
                            member.ready.set()
                    if room:
                        room[0].ready.set()
                    else:
                        del self.rooms[key]
        if job.error is not None:
            raise job.error


class _RetryRemaining(Exception):
    """A profile handler failed before commit and its group has to roll back."""


class _PoseCheckpoint:
    __slots__ = ("player", "scene", "visit", "position", "rotation")

    def __init__(self, player, scene, visit):
        self.player, self.scene, self.visit = player, scene, visit
        self.position, self.rotation = pb.Vector3(), pb.Vector3()

    def parameters(self):
        pos, rot = self.position.SerializeToString(), self.rotation.SerializeToString()
        if self.visit is None:
            return self.player, self.scene, pos, rot
        return pos, rot, self.player, self.scene, self.visit


class GameOutbox(queue.Queue):
    """Count queued and in-flight bytes, and let the writer collect adjacent frames."""
    max_bytes = 6 * 1024 * 1024
    batch_bytes = 64 * 1024

    def __init__(self):
        super().__init__(maxsize=128)
        self.outstanding = 0
        self._batched_extra = 0
        self.writer = None

    def attach(self, writer):
        with self.mutex:
            self.writer = writer
            if writer is not None and self._qsize():
                writer.wake()

    def _put(self, frame):
        idle = not self.queue
        super()._put(frame)
        if idle and self.writer is not None:
            wakes = _transaction_output.writer_wakes
            if wakes is None:
                self.writer.wake()
            else:
                wakes[self.writer] = None

    def offer(self, frame):
        with self.not_empty:
            queued = self._qsize()
            if queued + self._batched_extra >= self.maxsize or self.outstanding + len(frame) > self.max_bytes:
                return False
            self._put(frame)
            self.outstanding += len(frame)
            self.unfinished_tasks += 1
            if not queued:
                self.not_empty.notify()
            return True

    def next_write(self, block=True):
        with self.not_empty:
            while not self._qsize():
                if not block:
                    return NO_FRAME
                self.not_empty.wait()
            first = self._get()
            self.not_full.notify()
            if first is None or not self._qsize():
                return first
            size = len(first)
            frames = [first]
            # A sentinel is a FIFO fence for logout. Never wait to fill a write.
            while self._qsize():
                following = self.queue[0]
                if following is None or size + len(following) > self.batch_bytes:
                    break
                frames.append(self._get())
                size += len(following)
            # The original limit allowed one frame in sendall and 128 waiting.
            self._batched_extra = len(frames) - 1
        return b"".join(frames)

    def sent(self, size):
        with self.mutex:
            self.outstanding -= size
            self._batched_extra = 0


class _DedicatedWriter:
    """Original per-connection sender for realms prioritizing burst latency."""
    def __init__(self, session):
        self.outbox = session.outbox
        self.finished = Event()
        Thread(target=self._run, args=(session,), daemon=True, name="private-game-writer").start()

    def wake(self):
        try:
            self.outbox.put_nowait(None)
        except queue.Full:
            pass  # A busy sender checks running before its next wait.

    def _run(self, session):
        try:
            while session.running:
                frame = session.outbox.next_write()
                if frame is None:
                    break
                try:
                    session.sock.sendall(frame)
                except OSError:
                    session.disconnect()
                    break
                finally:
                    session.outbox.sent(len(frame))
        finally:
            self.finished.set()


class Session:
    def __init__(self, sock, slot, pid, name):
        self.sock=sock
        self.slot=slot
        self.player_id=pid
        self.player_name=name
        self.scene_id=9999
        self.start_at_plaza=False
        self.channel_id=self.chat_channel_id=1
        self.avatar_id=41101
        self.badge_id=0
        self.scene_player=pb.ScenePlayer()
        self.home_seat=None
        self.fashion_seat=None
        self.fashion_rider=None
        self.vehicle_seat=None
        self.vehicle_riders={}
        self.pos={}
        self.pose_checkpoint=None
        self.drop_items={}
        self.color_data=[None,None,pb.PosColor()]
        self.fishing=False
        self.dungeon=[0,0,0,-1]
        self.quests={}
        self.logout_requested=False
        self.running=True
        self.logged_in=self.remote=False
        self.restored_roster = False
        self.last_activity_at=0
        self.responses=[]
        self.commit_callbacks=[]
        self.pending_publish=None
        self.social_invite = self.social_clap = self.social_roll = None
        self.scene_membership=None
        self.scene_visit = None
        self.scene_presence_snapshot = None
        self.scene_presence_ping_deadlines = ()
        self.world_view=None
        self.indexed_nearby = self.indexed_world = None
        self.sequence=1
        self.outbox=GameOutbox()
        self.writer=None

    @property
    def outstanding(self):
        return self.outbox.outstanding

    def start_sender(self, senders):
        if senders is None:
            self.writer = _DedicatedWriter(self)
        else:
            self.writer = SessionWriter(senders, self)
            self.outbox.attach(self.writer)

    def publish(self):
        if self.pending_publish is not None:
            self.pending_publish.discard(self)
        frames,self.responses=self.responses,[]
        for frame in frames:
            if not self.outbox.offer(frame):
                self.disconnect()
                return

    def disconnect(self):
        self.running=False
        if self.writer is not None and not self.writer.finished.is_set():
            self.writer.wake()
        try:self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:pass
        self.sock.close()

    def send(self,msg_id,message,packet_id,is_bin=False,*,inventory_snapshot=False,broadcast=None):
        if msg_id == MsgId.SceneDataNotice:
            self.world_view = None  # The client rebuilds its scene, including on same-room refresh.
            if not is_bin and message.status == pb.StatusCode_OK:
                room = (self.scene_id, self.channel_id)
                self.scene_presence_snapshot = (room, {
                    peer.player_id: peer.scene_visit for peer in self.social_rooms.get(room, ())
                    if peer is not self and peer.running and peer.logged_in
                })
                now = time.monotonic()
                self.scene_presence_ping_deadlines = tuple(now + delay for delay in _SCENE_PRESENCE_PING_DELAYS)
        if (not is_bin and not self.restored_roster and msg_id in
                (MsgId.SceneDataNotice, MsgId.ServerSceneSyncDataNotice, MsgId.PlayerSceneSyncDataNotice)):
            from private_roster_view import legacy_scene
            message = legacy_scene(message, msg_id)
        if not is_bin and msg_id == MsgId.PackNotice and not inventory_snapshot:
            from private_channels import owned_pack
            message = owned_pack(self.player_id, message)
        if not is_bin and not inventory_snapshot and msg_id == MsgId.PackNotice and self.logged_in:
            from private_arcade_wallet import inventory_notice
            inventory_notice(self,message)
        if not is_bin and getattr(message, "status", 0) > pb.StatusCode_OK and hasattr(self, "stages"):
            self.stages.failure(msg_id, message.status)
            self.stages.failed_operation(getattr(self, "diagnostic_request", None), msg_id, message.status)
        data=message if is_bin else realm_uids.outgoing(message).SerializeToString()
        packets = _transaction_output.packets
        if packets is not None:
            target = packets.setdefault(self, [])
            if len(target) >= 512:
                raise ValueError("too many responses")
            if len(data) > MAX_BODY:
                raise ValueError("response too large")
            target.append((msg_id, data, packet_id))
            return
        self._stage_frame(msg_id, data, packet_id, broadcast)

    def _stage_frame(self, msg_id, data, packet_id, broadcast=None):
        if len(self.responses)>=512:
            raise ValueError("too many responses")
        n=0 if msg_id in (1002,1004,1006,1008) else self.sequence
        frame=broadcast(n) if broadcast is not None else encode(msg_id,data,packet_id,n)
        if not self.responses:
            self.response_sequence=self.sequence
        self.responses.append(frame)
        if n:
            self.sequence=1 if n==0xffffffff else n+1
        if self.pending_publish is not None:
            self.pending_publish.add(self)


class _TCP(socketserver.ThreadingTCPServer):
    daemon_threads=False
    allow_reuse_address=sys.platform!='win32'
    def __init__(self, address, handler, limit):
        self.request_queue_size = max(self.request_queue_size, limit)
        super().__init__(address, handler)

    def server_bind(self):
        if sys.platform=='win32' and hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()

    def process_request(self,request,client_address):
        with self.owner.connections_lock:
            admitted = len(self.owner.connections) < self.owner.connection_limit
            if admitted:
                self.owner.connections.add(request)
        if not admitted:
            self.shutdown_request(request)
            return
        try:
            request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.owner.release_connection(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.owner.release_connection(request)


from stage_diagnostics import StageDiagnostics
from unsupported_requests import OWNER_DISABLED, status_replies, unsupported_status


class _Connection(socketserver.BaseRequestHandler):
    def handle(self):
        session=None
        remote_player=None
        private_game_digest=None
        remote_resources=ExitStack()
        host=self.server.owner
        host.stages.connection(True)
        close_reason = 'server_stop'
        try:
            self.request.settimeout(8)
            head, body = receive(self.request)
            host.stages.message(head.msg_id)
            if head.msg_id != MsgId.VerifyLoginTokenReq:
                close_reason = 'protocol'
                return
            req = pb.VerifyLoginTokenReq.FromString(body)
            try:
                remote_grant=None
                if req.login_token.startswith(("oft_","ofh_")) or host.online_identity is None:
                    if host.remote_password:
                        slot = req.sdk_uid
                        if not isinstance(slot,str) or not SLOT.fullmatch(slot):
                            raise ValueError("wrong private profile")
                        with host.stages.login_step("realm_connect"):
                            remote_player=remote_resources.enter_context(
                                host.remote_password.connect_ticket(slot,req.login_token))
                        reply_uid, reply_account, reply_os = slot, 0, 0
                    else:
                        if req.login_token.startswith("ofh_") and host.native_accounts:
                            from realm_accounts import consume_first_launch
                            if not SLOT.fullmatch(req.sdk_uid):
                                raise ValueError("wrong private profile")
                            with host.identity._write() as authority:
                                slot = consume_first_launch(authority, req.login_token, int(host.identity._clock()), req.sdk_uid)
                        else:
                            from local_identity import consume_game_ticket
                            slot,private_game_digest=consume_game_ticket(host.identity,req.login_token)
                            if req.sdk_uid and req.sdk_uid != slot:
                                raise ValueError("wrong private profile")
                        reply_uid, reply_account, reply_os = slot, 0, 0
                else:
                    if host.native_accounts:
                        if host.native_accounts.requires_channel_verification():
                            with host.stages.login_step("channel"):
                                host.online_identity.verify_channel(req.sdk_uid,req.login_token,self.client_address[0])
                        with host.stages.login_step("local_handoff"):
                            selected = host.native_accounts.claim(self.request)
                        if host.remote_password:
                            remote_grant=selected
                            slot=selected.slot
                        else:
                            slot=selected
                    else:
                        slot = host.online_identity.authenticate(req.sdk_uid, req.login_token, self.client_address[0])
                    reply_uid, reply_account, reply_os = req.sdk_uid or slot, req.account_type, req.os
                if remote_player is not None:
                    pass
                elif remote_grant:
                    with host.stages.login_step("realm_connect"):
                        remote_player=remote_resources.enter_context(host.remote_password.connect(remote_grant))
                elif host.remote_realm:
                    remote_player=remote_resources.enter_context(host.remote_realm.connect(slot))
                else:
                    session=host._open(self.request,slot)
            except ValueError:
                host.stages.verified(False)
                close_reason = 'verify_rejected'
                failure = pb.VerifyLoginTokenRsp(status=pb.StatusCode_FAIL)
                self.request.sendall(encode(MsgId.VerifyLoginTokenRsp, failure.SerializeToString(), head.packet_id))
                return
            from private_chat_text import ProtectedChat
            (remote_player or session).chat_guard=ProtectedChat(req.sdk_uid,req.login_token,slot)
            host.stages.verified(True)
            del req, body
            verified = pb.VerifyLoginTokenRsp(status=pb.StatusCode_OK, user_id=(remote_player.player_id if remote_player else realm_uids.wire_uid(session.player_id)),
                                              sdk_uid=reply_uid, account_type=reply_account, os=reply_os, is_server_open=True)
            self.request.sendall(encode(MsgId.VerifyLoginTokenRsp, verified.SerializeToString(), head.packet_id))
            if remote_player is not None:
                remote_player.play(self.request,host)
                return
            # Unity can resume private preferences immediately after token verification.
            deadline = time.monotonic() + 8
            archive_reads = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                self.request.settimeout(remaining)
                head, body = receive(self.request)
                host.stages.message(head.msg_id)
                if head.msg_id != MsgId.GetArchiveInfoReq:
                    break
                if archive_reads >= 32:
                    close_reason = "protocol"
                    return
                archive_reads += 1
                response = host._read_archive(session, body)
                with host.scene_lock if response is not None else host.lock:
                    if response is None:
                        with db.conn:
                            host.handlers[MsgId.GetArchiveInfoReq].handle(session, body, head.packet_id)
                    else:
                        session.send(MsgId.GetArchiveInfoRsp, response, head.packet_id)
                    frames, session.responses = session.responses, []
                    host.pending_publish.discard(session)
                for frame in frames:
                    self.request.sendall(frame)
            if head.msg_id != MsgId.PlayerLoginReq:
                close_reason = 'protocol'
                return
            from client_build_catalog import BUILD, PATCH, source_edition
            from hidden_characters import supports_roster
            from realm_steam_recruit import edition as steam_edition
            login_request = pb.PlayerLoginReq.FromString(body)
            resource_version = login_request.resource_version
            session.restored_roster = supports_roster(resource_version)
            source_build = source_edition(resource_version)
            session.recruit_resource_build = source_build
            session.steam_recruit = steam_edition(source_build, login_request.client_version)
            # Release r9 omits this field. The retail model matches the server's
            # list against local card IDs, so an unversioned client can receive all editions.
            session.expanded_recruit = source_build not in (BUILD, PATCH)
            with host.storage_lock:
                info = db.get_players_info(session.player_id, "register_time,server_time_zone,last_login_time")
                from private_bottle_intro import PLAZA, SCENE
                from realm_accounts import is_native_resume

                reconnect = login_request.is_reconnect or is_native_resume(db.conn, slot, private_game_digest)
                first_tutorial = session.scene_id == SCENE and (info[2] or 0) < info[0]
                if not (reconnect or first_tutorial):
                    session.start_at_plaza = True
                    session.scene_id, session.channel_id = PLAZA, session.realm_rules.public_min
            login = pb.PlayerLoginRsp(status=pb.StatusCode_OK, server_time_ms=int(time.time()*1000),
                                      region_name="private", player_name=session.player_name,
                                      register_time=info[0], server_time_zone=info[1],
                                      scene_id=session.scene_id, channel_id=realm_uids.wire_channel_id(session.channel_id))
            self.request.sendall(encode(MsgId.PlayerLoginRsp, login.SerializeToString(), head.packet_id))
            # Winsock's native timed recv waits for a single socket without the
            # large select() frame per input worker. Linux poll handles high FDs.
            if sys.platform == "win32" or host.senders is None:
                self.request.settimeout(120)
                game_input = buffered_input(self.request)
            else:
                self.request.setblocking(False)
                game_input = buffered_input(self.request, timeout=120)
            session.start_sender(host.senders)
            while not host.closing.is_set():
                header,body=receive_buffered(game_input)
                host.stages.message(header.msg_id)
                if header.msg_id not in host.handlers and (
                        not session.logged_in or header.msg_id not in host.failure_replies):
                    close_reason = "unsupported_message"
                    return
                try:
                    host._handle(session,header.msg_id,header.packet_id,body)
                    if session.logout_requested:
                        if private_game_digest is not None:
                            from realm_accounts import end_native_session
                            end_native_session(host.identity,slot,private_game_digest,logout=True)
                        # Flush the native reply in FIFO order before normal leave/save cleanup.
                        try:
                            session.outbox.put(None, timeout=1)
                            session.writer.finished.wait(timeout=1)
                        except queue.Full:
                            pass
                        close_reason = "logout"
                        return
                except DecodeError:
                    close_reason = "handler_decode"
                    return
                except (ValueError, KeyError, IndexError, TypeError):
                    close_reason = "handler_data"
                    return
                except sqlite3.Error:
                    close_reason = "handler_storage"
                    return
                except Exception:
                    close_reason = "handler_error"
                    return
        except TimeoutError:
            close_reason = "timeout"
        except EOFError:
            close_reason = "eof"
        except (ConnectionError,OSError):
            close_reason = "transport"
        except (ValueError,DecodeError,KeyError,IndexError):
            close_reason = "protocol"
        except Exception:
            close_reason = "server_error"
        finally:
            host.stages.closed_because(close_reason)
            remote_resources.close()
            host.stages.connection(False)
            if session is not None:
                session.disconnect()
                host._leave(session)
                if private_game_digest is not None and not session.logout_requested and not getattr(session, "purged", False):
                    from realm_accounts import end_native_session
                    end_native_session(host.identity,slot,private_game_digest,logout=False)
                if session.writer is not None:session.writer.finished.wait()


class LocalGameService:
    """One packaged realm per process. A separate file-backed identity service issues tickets."""
    def online_slots(self):
        with self.scene_lock:
            return frozenset(self.active.keys())

    def online_activity(self):
        with self.scene_lock:
            return {slot: session.last_activity_at for slot, session in self.active.items()}

    @staticmethod
    def _update_notice(seconds):
        delay = "2 分钟" if seconds == _UPDATE_WARNING_SECONDS else f"{seconds} 秒"
        return pb.GmNotice(status=pb.StatusCode_OK, notice=[
            f"服务器将在约 {delay}后更新并短暂重启，请提前结束当前操作。"
        ])

    def warn_update(self, operation_id):
        with self.scene_lock:
            if self.listener is None or self.closing.is_set():
                raise StateBusy("The game realm is not accepting update warnings.")
            if self._update_warning is not None:
                current_id, deadline, recipients = self._update_warning
                remaining = max(0, ceil(deadline - time.monotonic()))
                if current_id == operation_id:
                    return {"remaining_seconds": remaining, "recipients": recipients}
                if remaining:
                    raise StateBusy("Another update warning is already active.")

            notice = self._update_notice(_UPDATE_WARNING_SECONDS).SerializeToString()
            broadcast = broadcast_frames(MsgId.GmNotice, notice)
            peers = tuple(s for s in self.active.values() if s.running and s.logged_in)
            for session in peers:
                session.send(MsgId.GmNotice, notice, 0, is_bin=True, broadcast=broadcast)
            self._publish_pending()
            deadline = time.monotonic() + _UPDATE_WARNING_SECONDS
            self._update_warning = (operation_id, deadline, len(peers))
            return {"remaining_seconds": _UPDATE_WARNING_SECONDS, "recipients": len(peers)}

    def kick_slot(self, slot, *, purge=False):
        with self.slot_available:
            with self.scene_lock:
                session = self.active.get(slot)
                pid = session.player_id if session is not None else None
                if pid is None and purge and db.conn is not None:
                    row = db.conn.execute("SELECT player_id FROM private_slots WHERE slot=?", (slot,)).fetchone()
                    if row:
                        pid = row[0]
                if purge:
                    if session is not None:
                        session.purged = True
                    if pid is not None:
                        self.pending_poses.pop(pid, None)
                        self.pending_dungeon_poses.pop(pid, None)
                        self.pending_reclaims.pop(pid, None)
            if session is None:
                return False
            session.disconnect()
            self.slot_available.wait_for(
                lambda: self.active.get(slot) is not session or self.closing.is_set(),
                timeout=3.0,
            )
            if purge and pid is not None:
                with self.scene_lock:
                    self.pending_poses.pop(pid, None)
                    self.pending_dungeon_poses.pop(pid, None)
                    self.pending_reclaims.pop(pid, None)
            return True

    def release_connection(self, request):
        with self.connections_lock:
            self.connections.discard(request)
            self.connections_lock.notify_all()

    def capacity(self, limit=None):
        if limit is not None:
            # Serialize disk and runtime updates in the same order for concurrent operators.
            # Admissions keep using the current value until the new setting has committed.
            with self.capacity_update_lock:
                updated = realm_rules.configure(self.data_dir, {"game_connections": limit}, next_start=True)
                with self.connections_lock:
                    self.connection_limit = updated.game_connections
                    return {"limit": self.connection_limit, "used": len(self.connections)}
        with self.connections_lock:
            return {"limit": self.connection_limit, "used": len(self.connections)}

    def __init__(self,identity,data_dir,resources,bind="127.0.0.1",port=11033):
        self.identity=identity
        self.data_dir=Path(data_dir).resolve()
        self.stages=StageDiagnostics(self.data_dir)
        self.realm_rules=realm_rules.load(identity)
        self.resources=Path(resources).resolve()
        self.online_identity=OnlineIdentity.configured(identity,bind)
        from native_account_seats import NativeAccountSeats
        self.native_accounts=NativeAccountSeats.configured(identity,bind)
        if self.native_accounts and not self.online_identity:
            raise ValueError("The retail Windows client requires its configured channel verifier")
        from remote_password import RemotePassword
        self.remote_password=RemotePassword.configured(identity,bind)
        self.remote_realm=None if self.remote_password else RemoteRealm.configured(identity,bind)
        if self.native_accounts:
            self.native_accounts.remote=self.remote_password
        self.bind=bind
        self.port=port
        self.connection_limit = self.realm_rules.game_connections
        self.capacity_update_lock = Lock()
        self.storage_lock = RLock()
        self.scene_lock = RLock()
        self.lock = _GameplayLock(self.storage_lock, self.scene_lock)
        self.slot_available=Condition(self.storage_lock)
        self.chat_rooms = _WriteQueues()
        self.profile_writes = _WriteQueues()
        self.connections_lock=Condition()
        self.connections=set()
        self.closing=Event()
        self.active={}
        self._update_warning = None
        self.scene_members={}
        self.session_sequence=0
        self.pending_publish=set()
        self.pending_poses={}
        self.pending_dungeon_poses={}
        self.pending_reclaims={}
        self.pose_flush_interval=1.0
        self.listener=None
        self.senders=None
        self.thread=None
        self.maintenance_thread = None
        self.performance = None
        self.handlers={}
        self.readers = None
        self.inventory_readers = None
        self.chat_history_readers = None
        self.failure_replies=status_replies()
        from federated_game import configured as configure_world
        self.world = configure_world(self)

    def start(self):
        sender_mode = os.getenv("OF_GAME_SEND_MODE", "shared")
        if sender_mode not in ("shared", "dedicated"):
            raise ValueError("OF_GAME_SEND_MODE must be shared or dedicated")
        performance = GamePerformance.configured(self.data_dir)
        if self.listener is not None or not _runtime_owner.acquire(blocking=False):
            raise RuntimeError("A game realm is already running in this process")
        try:
            self.closing.clear()
            self._update_warning = None
            self.next_pose_flush=time.monotonic()+self.pose_flush_interval
            self.data_dir.mkdir(parents=True,exist_ok=True)
            res_loader.init(self.resources)
            from private_welcome_mail import notice_text
            self.welcome_text = notice_text(self.data_dir)
            open_game_database(self.identity, self.data_dir)
            from private_moon_spots import setup as setup_moon_spots
            setup_moon_spots(db.conn)
            from private_actions_study import setup as setup_studied_actions
            setup_studied_actions(db.conn)
            self.next_moon_cleanup = time.monotonic() + 30
            import private_gomoku
            self.gomoku = private_gomoku
            self.gomoku.initialize(db.conn,self.scene_members)
            from private_campfires import Campfires
            self.campfires = Campfires(self._broadcast_scene)
            from private_inventory import initialize as setup_inventory
            setup_inventory()
            from private_weapon_stats import migrate as migrate_weapon_rolls
            migrate_weapon_rolls(db.conn)
            from private_field_gathering import setup as setup_gathering
            setup_gathering()
            from private_mp_teams import initialize as setup_mp_teams
            setup_mp_teams()
            from private_gacha import setup as setup_gacha
            setup_gacha()
            from private_intervals import setup as setup_intervals
            setup_intervals()
            from private_friends import setup as setup_friends
            setup_friends()
            from private_chat import HistoryReaders, setup as setup_chat
            setup_chat()
            self.readers = WalReaders(self.data_dir / "game.sqlite")
            self.chat_history_readers = HistoryReaders(self.readers)
            with db.conn:
                realm_uids.initialize(db.conn,self.realm_rules.uid_start)
                from realm_gm import setup as setup_gm
                setup_gm(db.conn)
                from save_import_service import schema as import_schema,cleanup_expired
                import_schema(db.conn)
                cleanup_expired(db.conn)
                self.next_import_cleanup=time.monotonic()+60
            from private_channels import setup as setup_channels
            setup_channels(self.realm_rules)
            self.pending_reclaims.clear()  # Startup has reclaimed all offline public placements.
            self._flush_poses()  # Retry a failed final checkpoint when restarting the same realm.
            from private_activity_rewards import setup as setup_activity_rewards
            setup_activity_rewards()
            from private_entitlements import catalog, migrate
            self.entitlements = catalog(bool(self.realm_rules.starter_teachable_actions))
            migrate(db.conn,self.entitlements)
            self.scene_ids={r["ID"] for r in res_loader.res["ScenesConfigAsset"]["Scenes"] if r.get("Born")}
            self.initial_scene = int(next(row["values"][0] for row in res_loader.res["GlobalConfig"]["config"]["datas"]
                                          if row["key"] == "Player_Initial_Scenario_ID"))
            if self.initial_scene not in self.scene_ids:
                raise ValueError("Initial scene lacks an authored player spawn")
            for f in sorted((UPSTREAM/"handlers").glob("*.py")):
                if f.stem.startswith('_'):continue
                if getattr(MsgId,f.stem+"Req",None) in OWNER_DISABLED:
                    continue
                handler=importlib.import_module("handlers."+f.stem).Handler()
                if handler.msg_id in OWNER_DISABLED:
                    continue
                self.handlers[handler.msg_id]=handler
            self.listener=_TCP((self.bind,self.port),_Connection,self.realm_rules.game_connections)
            self.listener.owner=self
            self.port=self.listener.server_address[1]
            if self.world is not None:
                self.world.start(db.conn)
            if sender_mode == "shared":
                self.senders = RealmSenders.configured()
            from inventory_read_workers import InventoryReadWorkers
            self.inventory_readers = InventoryReadWorkers.configured(self.data_dir / "game.sqlite", db.conn)
            self.performance = performance
            self.lock.profile = performance is not None
            if performance is not None:
                workers = len(self.inventory_readers.shards) if self.inventory_readers is not None else 0
                performance.configuration(db.conn, sender_mode, workers)
            self.thread=Thread(target=self.listener.serve_forever,daemon=True,name="private-game")
            maintenance = Thread(target=self._run_maintenance, daemon=True, name="private-game-maintenance")
            maintenance.start()
            self.maintenance_thread = maintenance
            self.thread.start()
        except BaseException:
            self.closing.set()
            if self.maintenance_thread is not None:
                self.maintenance_thread.join()
                self.maintenance_thread = None
            if self.inventory_readers is not None:
                self.inventory_readers.close()
                self.inventory_readers = None
            if self.world is not None:
                self.world.close()
            if self.listener is not None:
                self.listener.server_close(); self.listener=None
            if self.senders is not None:
                self.senders.close()
                self.senders = None
            if self.readers is not None:
                self.readers.close()
                self.readers = None
                self.chat_history_readers = None
            if db.conn is not None:
                db.conn.close();db.conn=None
            _runtime_owner.release()
            raise

    def _run_maintenance(self):
        # The acceptor never waits for the game database. One maintenance
        # thread advances timers even when the realm has no incoming clients.
        while not self.closing.wait(0.5):
            try:
                self._maintain()
            except Exception:
                _log.exception("Unexpected realm maintenance failure")
            if self.performance is not None:
                self.performance.report()

    def _maintain(self):
        now = time.monotonic()
        if now>=self.next_import_cleanup:
            self.next_import_cleanup=now+60
            from save_import_service import cleanup_expired
            with self.lock:
                try:
                    with db.conn:cleanup_expired(db.conn)
                except sqlite3.Error:
                    _log.exception("Could not prune expired import tickets and previews")
        if self.gomoku.due():
            with self.lock:
                try:
                    with db.conn:
                        self.gomoku.expire()
                    self._publish_pending()
                except sqlite3.Error:
                    self._discard_pending()
                    self.gomoku.next_alarm=1
                    _log.exception("Could not settle expired chessboards, will retry")
        if self.campfires.due():
            with self.lock:
                try:
                    if self.campfires.expire():
                        self._publish_pending()
                except sqlite3.Error:
                    _log.exception("Could not expire campfires, will retry")
        if now >= self.next_moon_cleanup:
            self.next_moon_cleanup = now + 30
            with self.lock:
                try:
                    from private_moon_spots import expire
                    with db.conn:
                        expire(self.scene_members)
                    self._publish_pending()
                except sqlite3.Error:
                    self._discard_pending()
                    _log.exception("Could not expire wish beacons, will retry")
        if now >= self.next_pose_flush:
            self.next_pose_flush = now + self.pose_flush_interval
            if not (self.pending_poses or self.pending_dungeon_poses or self.pending_reclaims):
                return
            with self.storage_lock:
                try:
                    self._flush_poses()
                except sqlite3.Error:
                    _log.exception("Could not checkpoint player movement, will retry")
                if self.pending_reclaims:
                    with self.scene_lock:
                        for pid in tuple(self.pending_reclaims):
                            try:
                                self._reclaim_departed(pid)
                            except Exception:
                                _log.exception("Could not reclaim disconnected player's furniture, will retry")

    def _prepare_role(self,slot,name,row):
        """Prepare the same native role for a first login or a new-account import."""
        if row:
            pid=row[0]
        else:
            # Do not assign pre-existing, unrelated players from a database imported without its realm mapping.
            pid=realm_uids.next_uid(db.conn)
            if pid>=0xffffffff:raise ValueError("No free gameplay player ID")
            db.conn.execute("INSERT INTO private_slots(player_id,slot) VALUES (?,?)",(pid,slot))
        account=db.conn.execute("SELECT player_name FROM players WHERE player_id=?",(pid,)).fetchone()
        if account is None:
            db.init_player(pid)
            # Ticket verification on other connections writes the attached identity
            # file. Acquire its write lock on first access, before reading the birthday.
            profile = db.conn.execute("DELETE FROM authority.realm_first_profiles WHERE slot=? RETURNING birthday",
                                      (slot,)).fetchone()
            if profile and profile[0]:
                db.conn.execute("UPDATE players SET birthday=? WHERE player_id=?", (profile[0], pid))
            db.conn.execute("INSERT INTO player_kv(player_id,ns,k,v) VALUES(?,'profile','bottle_intro','active')",(pid,))
            db.conn.execute("INSERT OR IGNORE INTO private_locations(player_id,scene,channel) VALUES(?,?,?)",
                            (pid,self.initial_scene,self.realm_rules.public_min))
        from private_entitlements import grant
        grant(db.conn,pid,self.entitlements)
        from local_identity import chosen_name, visible_nickname
        stored = account[0] if account else None
        repair = not visible_nickname(name) or (account is not None and not visible_nickname(stored))
        if not repair:
            profile = db.conn.execute("""SELECT p.nickname,
                EXISTS(SELECT 1 FROM authority.realm_accounts a WHERE a.slot=p.slot) OR
                EXISTS(SELECT 1 FROM authority.realm_named_profiles n WHERE n.slot=p.slot)
                FROM authority.profiles p WHERE p.slot=?""", (slot,)).fetchone()
            if profile is None:
                raise ValueError("Unknown private profile")
            name, named = profile
            repair = not visible_nickname(name)
        if repair:
            from realm_accounts import available_generated_name
            from save_import_identity import nickname_status
            # Reserve the identity writer before choosing or changing any name.
            db.conn.execute("UPDATE authority.profiles SET nickname=nickname WHERE 0")
            current = db.conn.execute("SELECT nickname FROM authority.profiles WHERE slot=?", (slot,)).fetchone()
            if current is None:
                raise ValueError("Unknown private profile")
            name = current[0]
            for candidate in (name, stored):
                if nickname_status(db.conn,slot,pid,candidate) == "available":
                    proposed, key = chosen_name(candidate)
                    break
            else:
                proposed, key = available_generated_name(self.identity,db.conn,slot)
            db.conn.execute("UPDATE authority.profiles SET nickname=?,name_key=? WHERE slot=?",
                            (proposed,key,slot))
        elif named:
            proposed = name
        elif account is None:
            proposed=name.strip()
            suffix=0
            while db.conn.execute("SELECT 1 FROM players WHERE player_id!=? AND player_name=?",(pid,proposed)).fetchone():
                suffix+=1
                ending="-"+str(pid)+(("-"+str(suffix)) if suffix>1 else "")
                proposed=name.strip()[:16-len(ending)]+ending
        else:
            proposed=stored
        if proposed != stored:
            db.conn.execute("UPDATE players SET player_name=? WHERE player_id=?",(proposed,pid))
        from private_explore import grant_private_permits
        grant_private_permits(pid)
        return pid,proposed

    def _open(self,sock,slot):
        with self.slot_available:
            # A newly verified private ticket may arrive just before the previous worker observes FIN.
            # Do not take over or invalidate a live session.
            available = self.slot_available.wait_for(
                lambda: slot not in self.active or self.closing.is_set(), timeout=1.0)
            if not available or self.closing.is_set():
                raise ValueError("Profile already connected or server stopping")
            name = self.identity.profile_name(slot)
            row=db.conn.execute("SELECT player_id FROM private_slots WHERE slot=?",(slot,)).fetchone()
            if row:
                # A failed disconnect checkpoint must complete before the next session reads its save.
                self._flush_poses(row[0])
                if row[0] in self.pending_reclaims:
                    with self.scene_lock:
                        self._reclaim_departed(row[0])
            with db.conn:
                # The new session is private until its role is committed. Current
                # players can keep exchanging positions during admission.
                imported = db.conn.execute("SELECT state,sealed FROM private_import_receipt WHERE slot=?", (slot,)).fetchone()
                if imported and not imported[1]:
                    # Sealing releases a name reservation in the identity file.
                    db.conn.execute("UPDATE authority.profiles SET nickname=nickname WHERE 0")
                pid,proposed=self._prepare_role(slot,name,row)
                if self.world is not None:
                    self.world.check_uid(pid)
                # Import prepares a role before its first native login. Only a normal new
                # role (or a reverted import) receives the starter loadout.
                if row is None or (imported and imported[0] == "undone"):
                    receipt = db.conn.execute("INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?, 'private_entitlements', 'starter-roster-v1')", (pid,))
                    if receipt.rowcount:
                        from private_entitlements import grant_new_roster
                        grant_new_roster(pid)
                from private_entitlements import restore_unfinished_roster
                restore_unfinished_roster(pid)
                from save_import_service import seal_native_entry
                seal_native_entry(db.conn,slot)
                from save_import_fishing import apply_floor, sealed_floor
                apply_floor(db.conn,pid,max(self.realm_rules.fishing_min_level,sealed_floor(db.conn,pid,slot)))
                s=Session(sock,slot,pid,proposed)
                s.pending_publish = self.pending_publish
                self.session_sequence += 1
                s.admission_order = self.session_sequence
                s.social_rooms = self.scene_members
                s.broadcast_scene = self._broadcast_scene
                s.campfires = self.campfires
                s.dye_texture_dir = self.resources / "swirlnoisetexture"
                s.entitlements = self.entitlements
                s.realm_rules = self.realm_rules
                s.welcome_text = self.welcome_text
                s.stages = self.stages
                from private_channels import restore
                saved=db.conn.execute("SELECT scene,channel FROM private_locations WHERE player_id=?",(pid,)).fetchone()
                s.valid_scenes=self.scene_ids
                restore(s,saved,self.scene_ids)
            with self.scene_lock:
                scene_data.register_session(s)
                self.active[slot]=s
            return s

    def _handle(self,s,msg_id,packet_id,body):
        if self.performance is not None:
            operation = msg_id if msg_id in self.handlers else "other"
            return self.performance.request(operation, self._handle_request, s, msg_id, packet_id, body)
        if not self.stages.enabled:
            return self._dispatch(s, msg_id, packet_id, body)
        return self._handle_request(s, msg_id, packet_id, body)

    def _handle_request(self,s,msg_id,packet_id,body):
        if not self.stages.enabled or msg_id not in self.stages.variant_requests:
            return self._dispatch(s,msg_id,packet_id,body)
        s.diagnostic_request = (msg_id, body)
        try:
            return self._dispatch(s,msg_id,packet_id,body)
        finally:
            s.diagnostic_request = None

    def _read_archive(self, session, body):
        respond = self.handlers[MsgId.GetArchiveInfoReq].response
        try:
            # An idle main connection already has the hot pages. Under write
            # contention a WAL reader can serve the last committed value.
            if self.storage_lock.acquire(False):
                try:
                    if not db.conn.in_transaction:
                        return respond(session.player_id, body, db.conn)
                finally:
                    self.storage_lock.release()
            with self.readers.borrow() as reader:
                if reader is not None:
                    return respond(session.player_id, body, reader)
        except (sqlite3.Error, DecodeError):
            # An old save may still need its table created by the writer.
            # Gameplay applies its ordinary decoding and action-lock rules.
            pass
        return None

    def _dispatch(self,s,msg_id,packet_id,body):
        if msg_id not in self.handlers:
            if not s.logged_in or msg_id not in self.failure_replies:
                raise ValueError("Unsupported gameplay command")
            request, reply, reply_id = self.failure_replies[msg_id]
            if msg_id not in OWNER_DISABLED:
                request.FromString(body)
            self.stages.unsupported(msg_id)
            with self.lock:
                s.send(reply_id,reply(status=unsupported_status(msg_id)),packet_id)
                s.publish()
            return
        body=realm_uids.incoming(msg_id,body)
        if not s.logged_in and msg_id not in (MsgId.PlayerMainDataReq, MsgId.PlayerPingReq,
                                              MsgId.ChangeNickNameReq, MsgId.GetArchiveInfoReq):
            raise ValueError("Request main data before other gameplay")
        if msg_id == MsgId.PlayerSceneRecordReq:
            senders = getattr(self, "senders", None)
            wakes = None
            if senders is not None and _transaction_output.writer_wakes is None:
                wakes = _transaction_output.writer_wakes = {}
            try:
                with timed_lock(self.scene_lock, "scene"):
                    if (not s.dungeon[0] and s.scene_membership == (s.scene_id, s.channel_id)
                            and not getattr(s, "action_challenge", False)):
                        return self._public_movement(s, body, packet_id)
            finally:
                if wakes is not None:
                    _transaction_output.writer_wakes = None
                    _flush_wakes(senders, wakes)
        if msg_id == MsgId.GetArchiveInfoReq and not getattr(s, "action_challenge", False):
            response = self._read_archive(s, body)
            if response is not None:
                with self.scene_lock:
                    if not getattr(s, "action_challenge", False):
                        s.send(MsgId.GetArchiveInfoRsp, response, packet_id)
                        self._publish_pending()
                        return
        if msg_id in _PLAYER_DATA_REQUESTS:
            return self._dispatch_player_data(s, msg_id, packet_id, body)
        if (msg_id in _BAG_PAGES and self.inventory_readers is not None and s.logged_in
                and not getattr(s, "action_challenge", False) and self._read_worker_page(s, msg_id, packet_id, body)):
            return
        if msg_id in _PROFILE_WRITES:
            job = _QueuedWrite(s, packet_id, (msg_id, body))
            return self.profile_writes.submit(None, job, self.storage_lock, self._commit_profiles)
        if msg_id == MsgId.SendChatMsgReq and not getattr(s, "action_challenge", False):
            from private_chat import DM, NEAR, prepare_text
            text = prepare_text(s, body)
            if text is not None:
                if text.kind == DM:
                    key = (DM, min(s.player_id, text.peer), max(s.player_id, text.peer))
                else:
                    key = (text.kind, s.channel_id if text.kind == NEAR else s.chat_channel_id)
                return self.chat_rooms.submit(key, _QueuedWrite(s, packet_id, text), self.storage_lock, self._commit_chat)
        if msg_id==MsgId.ChangeSceneChannelReq and s.dungeon[0]:
            with self.lock:
                s.send(MsgId.ChangeSceneChannelRsp,pb.ChangeSceneChannelRsp(status=pb.StatusCode_BAD_REQ),packet_id)
                s.publish()
            return
        if msg_id == MsgId.SPOperateReq:
            from private_secondary_password import prepare
            body = prepare(self.lock, s, body, packet_id)
        if msg_id == MsgId.UploadPhotoShareReq and not getattr(s, "action_challenge", False):
            from private_photos import prepare_upload, upload_slots
            with upload_slots:
                prepared = prepare_upload(body, packet_id)
                return self._dispatch_gameplay(s, msg_id, packet_id, prepared)
        if msg_id == MsgId.PrivateChatMsgRecordReq and not getattr(s, "action_challenge", False):
            with self.chat_history_readers.prepare(s.player_id, body) as prepared:
                return self._dispatch_player_data(s, msg_id, packet_id, prepared)
        if getattr(self, "senders", None) is not None and _transaction_output.writer_wakes is None:
            # Enqueue committed responses in order, then wake the socket loop(s)
            # in one batch outside the gameplay locks. Keep disconnect immediate.
            wakes = _transaction_output.writer_wakes = {}
            try:
                return self._dispatch_gameplay(s, msg_id, packet_id, body)
            finally:
                _transaction_output.writer_wakes = None
                _flush_wakes(self.senders, wakes)
        return self._dispatch_gameplay(s, msg_id, packet_id, body)

    def _read_worker_page(self, session, msg_id, packet_id, body):
        from utils.inventory_index import role_revision

        request, reply, reply_id = self.failure_replies[msg_id]
        try:
            req = request.FromString(body)
        except DecodeError:
            return False
        if not 128 <= req.end_index - req.start_index <= 512 or getattr(req, "weapon_system_type", 0):
            return False
        uid = session.player_id
        result = self.inventory_readers.read(uid, _BAG_PAGES[msg_id], req.start_index, req.end_index)
        if result is None:
            return False
        revision, payload = result
        try:
            uid_revision = realm_uids.outgoing_revision()
            response = reply.FromString(payload)
            if response.status != pb.StatusCode_OK:
                return False
            translated = realm_uids.outgoing(response)
            if translated is not response:
                payload = translated.SerializeToString()
            with self.readers.borrow() as reader:
                if reader is None:
                    return False
                with self.scene_lock:
                    if (getattr(session, "action_challenge", False) or len(payload) > MAX_BODY
                            or session.player_id != uid or uid_revision != realm_uids.outgoing_revision()
                            or role_revision(reader, uid) != revision):
                        return False
                    session.send(reply_id, payload, packet_id, is_bin=True)
                    self._publish_pending()
                    return True
        except (sqlite3.Error, DecodeError):
            return False

    def _public_movement(self, session, body, packet_id):
        # The public recorder updates an in-memory pose. Checkpointing and dungeon
        # movement still use both locks and the authoritative database connection.
        notice_sync.tod_time = int((21600 + time.time() * 50) % 86400)
        try:
            result = self.handlers[MsgId.PlayerSceneRecordReq].handle(session, body, packet_id)
            # The native recorder sends only after the scene is loaded. The
            # room may have changed while the client was applying its entry snapshot.
            presence_ready = result is not None and session.scene_presence_snapshot is not None
            if presence_ready:
                self._stage_scene_presence(session)
            movement_frames = self._drain_scene_events(prepare_movement=True)
            if result is not None:
                self._movement(session, result)
        except BaseException:
            self._discard_pending()
            scene_data._scene_action.clear()
            scene_data._scene.clear()
            scene_data._rec_list.clear()
            raise
        if presence_ready:
            session.scene_presence_snapshot = None
            session.scene_presence_ping_deadlines = ()
        if movement_frames:
            # All frames are valid, and the public pose is ready. Writers use the
            # same FIFO, frame and byte limits as committed gameplay responses.
            for peer, frame in movement_frames:
                sequence = peer.sequence
                if sequence:
                    peer.sequence = 1 if sequence == 0xffffffff else sequence + 1
                if peer.running and not peer.outbox.offer(frame):
                    peer.disconnect()
        self._publish_pending()

    def _dispatch_player_data(self, session, msg_id, packet_id, body):
        senders = getattr(self, "senders", None)
        wakes = None
        if senders is not None and _transaction_output.writer_wakes is None:
            wakes = _transaction_output.writer_wakes = {}
        try:
            with timed_lock(self.storage_lock, "storage"):
                with timed_transaction(db.conn):
                    output = self._capture_player_data(session, msg_id, packet_id, body)
                with timed_lock(self.scene_lock, "publish_scene"):
                    notice_sync.tod_time = int((21600 + time.time() * 50) % 86400)
                    self._stage_player_output(output)
                    self._publish_pending()
        finally:
            if wakes is not None:
                _transaction_output.writer_wakes = None
                _flush_wakes(senders, wakes)

    def _capture_player_data(self, session, msg_id, packet_id, body):
        # The caller owns storage. Only movement can overtake this transaction.
        # Capture serialized payloads on this worker, including nested inventory
        # notices. Concurrent movement on another worker can use live sequences.
        packets = {}
        _transaction_output.packets = packets
        try:
            if getattr(session, "action_challenge", False):
                pair = self.failure_replies.get(msg_id)
                if pair:
                    session.send(pair[2], pair[1](status=pb.StatusCode_PLAYER_OPERATION_LOCKED), packet_id)
            else:
                self.handlers[msg_id].handle(session, body, packet_id)
        except BaseException:
            session.commit_callbacks.clear()
            raise
        finally:
            _transaction_output.packets = None
        callbacks, session.commit_callbacks = session.commit_callbacks, []
        return packets, callbacks

    @staticmethod
    def _stage_player_output(output):
        packets, callbacks = output
        for peer, payloads in packets.items():
            for payload in payloads:
                peer._stage_frame(*payload)
        for callback, args in callbacks:
            callback(*args)

    def _commit_profiles(self, batch):
        def prepare(job):
            msg_id, body = job.request
            return self._capture_player_data(job.session, msg_id, job.packet_id, body)
        self._commit_group(batch, prepare, lambda job: self._stage_player_output(job.result),
                           "UPDATE players SET head=head WHERE 0", savepoints=False)

    def _commit_chat(self, batch):
        import private_chat
        def prepare(job):
            if not getattr(job.session, "action_challenge", False):
                return private_chat.append_text(job.session, job.request)
            if MsgId.SendChatMsgReq in self.failure_replies:
                return private_chat.TextResult(pb.SendChatMsgRsp(status=pb.StatusCode_PLAYER_OPERATION_LOCKED))
        def stage(job):
            private_chat.stage_text(job.session, job.packet_id, job.result)
        self._commit_group(batch, prepare, stage, "UPDATE private_chat_messages SET sent=sent WHERE 0")

    @staticmethod
    def _write_batch(batch, prepare, reserve, savepoints):
        conn = db.conn
        grouped = len(batch) > 1
        isolated = grouped and savepoints
        with timed_transaction(conn):
            if grouped and not conn.in_transaction:
                # Reserve the game file before permission/cooldown reads. An
                # external writer otherwise makes the WAL snapshot unwriteable.
                # BEGIN IMMEDIATE would also reserve the attached identity DB.
                conn.execute(reserve)
            for job in batch:
                if isolated:
                    conn.execute("SAVEPOINT player_write")
                try:
                    job.result = prepare(job)
                except Exception as exc:
                    if not grouped:
                        raise
                    job.error = exc
                    if not isolated:
                        raise _RetryRemaining from exc
                    conn.execute("ROLLBACK TO player_write")
                if isolated:
                    conn.execute("RELEASE player_write")

    def _commit_group(self, batch, prepare, stage, reserve, *, savepoints=True):
        try:
            self._write_batch(batch, prepare, reserve, savepoints)
        except _RetryRemaining:
            if db.conn.in_transaction:
                raise
            # Short profile writes normally succeed. Pay for per-request SQL
            # savepoints only on recovery, after the failed transaction rolled back.
            remaining = [job for job in batch if job.error is None]
            if remaining:
                self._commit_group(remaining, prepare, stage, reserve, savepoints=True)
            return
        except sqlite3.IntegrityError:
            if len(batch) == 1 or db.conn.in_transaction:
                raise
            # A deferred constraint can fail only at the outer commit. SQLite
            # has rolled it back. These plain writes have produced no visible
            # output, so recover unrelated players individually. Never replay an
            # ambiguous disk error or a currency/reward operation.
            for job in batch:
                if job.error is not None:
                    continue
                job.result = None
                try:
                    self._write_batch((job,), prepare, reserve, False)
                except Exception as exc:
                    job.error = exc
        # Membership, freeze/blacklist changes and competing writes still hold storage.
        # A movement may have advanced a receiver's native sequence during the disk flush.
        senders = getattr(self, "senders", None)
        wakes = None
        if senders is not None and _transaction_output.writer_wakes is None:
            wakes = _transaction_output.writer_wakes = {}
        try:
            with timed_lock(self.scene_lock, "publish_scene"):
                notice_sync.tod_time = int((21600 + time.time() * 50) % 86400)
                for job in batch:
                    if job.error is None and job.result is not None:
                        try:
                            stage(job)
                            self._publish_pending()
                        except Exception as exc:
                            self._discard_pending()
                            job.error = exc
        finally:
            if wakes is not None:
                _transaction_output.writer_wakes = None
                _flush_wakes(senders, wakes)

    def _dispatch_gameplay(self, s, msg_id, packet_id, body):
        # Channel admission is transactional in the scene-switch handler.
        with self.lock:
            if (getattr(s, "action_challenge", False) and
                    msg_id not in (MsgId.UnfreezePlayerActionReq, MsgId.PlayerPingReq)):
                pair = self.failure_replies.get(msg_id)
                if pair:
                    s.send(pair[2], pair[1](status=pb.StatusCode_PLAYER_OPERATION_LOCKED), packet_id)
                    self._publish_pending()
                return
            if msg_id in (MsgId.ChangeSceneChannelReq, MsgId.DungeonEnterReq, MsgId.DungeonExitReq, MsgId.DungeonRepeatEnterReq):
                # Scene construction reads committed poses, including switches to this same scene.
                self._flush_poses(s.player_id)
            previous_key = s.scene_membership
            activity_at = 0
            try:
                with timed_transaction(db.conn):
                    if s.logged_in and msg_id==MsgId.PlayerMainDataReq:
                        raise ValueError("Request main data once per session")
                    notice_sync.tod_time=int((21600+time.time()*50)%86400)
                    result = self.handlers[msg_id].handle(s,body,packet_id)
                    if s.logged_in and msg_id in (MsgId.PlayerMainDataReq, MsgId.PlayerPingReq):
                        activity_at = int(time.time())
                        if msg_id == MsgId.PlayerMainDataReq:
                            db.conn.execute("UPDATE players SET last_login_time=MAX(COALESCE(last_login_time,0),?) "
                                            "WHERE player_id=?", (activity_at, s.player_id))
                    if msg_id in (MsgId.ChangeSceneChannelReq,MsgId.PlayerMainDataReq):
                        db.conn.execute("INSERT OR REPLACE INTO private_locations(player_id,scene,channel) VALUES(?,?,?)",(s.player_id,s.scene_id,s.channel_id))
                    if msg_id == MsgId.PlayerMainDataReq and s.start_at_plaza:
                        lead = s.scene_player.team.char1
                        db.conn.execute("INSERT OR REPLACE INTO private_poses VALUES(?,?,?,?)",
                                        (s.player_id, s.scene_id, lead.pos.SerializeToString(), lead.rot.SerializeToString()))
                    key = (s.scene_id,s.channel_id) if s.logged_in and not s.dungeon[0] else None
                    if previous_key is not None and previous_key!=key:
                        from private_mp_rooms import scene_departed
                        scene_departed(s,previous_key)
                        self.gomoku.depart(s.player_id)
                    self._index_scene(s,key)
                    self._drain_scene_events()
            except BaseException:
                s.commit_callbacks.clear()
                self._index_scene(s,previous_key)
                self.gomoku.next_alarm=1
                self._discard_pending()
                scene_data._scene_action.clear()
                scene_data._scene.clear()
                scene_data._rec_list.clear()
                raise
            if msg_id == MsgId.PlayerMainDataReq:
                s.start_at_plaza = False
                if s.logged_in and self._update_warning is not None:
                    remaining = ceil(self._update_warning[1] - time.monotonic())
                    if remaining > 0:
                        s.send(MsgId.GmNotice, self._update_notice(remaining), 0)
            if activity_at:
                s.last_activity_at = max(s.last_activity_at, activity_at)
            if msg_id == MsgId.PlayerPingReq and s.scene_presence_ping_deadlines:
                now = time.monotonic()
                if now >= s.scene_presence_ping_deadlines[0]:
                    # A stationary client may never send a scene recorder. An
                    # early and a late heartbeat retry cover shorter and longer loads.
                    self._stage_scene_presence(s)
                    s.scene_presence_ping_deadlines = tuple(d for d in s.scene_presence_ping_deadlines if d > now)
            scene_data.sync_chat_channels(s)
            if previous_key != s.scene_membership:
                from private_vehicle_seats import depart as leave_vehicle
                leave_vehicle(s)
                s.social_invite = s.social_clap = s.social_roll = None
                s.study_offer = None
                s.active_challenge = None
                s.fishing_cast = None
            if s.commit_callbacks:
                from private_request import flush_committed
                flush_committed(s)
            if msg_id==MsgId.PlayerSceneRecordReq and result is not None:
                self._movement(s,result)
            self._publish_pending()

    def _stage_scene_presence(self, session):
        room, snapshot = session.scene_presence_snapshot
        if room != session.scene_membership:
            return
        current = {peer.player_id: peer for peer in self.scene_members.get(room, ())
                   if peer is not session and peer.running and peer.logged_in}
        departed = ((pid, None) for pid, visit in snapshot.items()
                    if pid not in current or current[pid].scene_visit is not visit)
        arrivals = sorted((peer for pid, peer in current.items() if snapshot.get(pid) is not peer.scene_visit),
                          key=lambda peer: peer.admission_order)
        notice = pb.ServerSceneSyncDataNotice(status=pb.StatusCode_OK)
        for changes in (departed, ((peer.player_id, peer.scene_player) for peer in arrivals)):
            for pid, player in changes:
                action = notice.data.add(player_id=pid).server_data.add()
                action.action_type = pb.SceneActionType_LEAVE if player is None else pb.SceneActionType_ENTER
                if player is not None:
                    action.player.CopyFrom(player)
                if len(notice.data) == _SCENE_PRESENCE_BATCH:
                    session.send(MsgId.ServerSceneSyncDataNotice, notice, 0)
                    notice.ClearField("data")
        if notice.data:
            session.send(MsgId.ServerSceneSyncDataNotice, notice, 0)

    def _index_scene(self,s,key):
        previous = s.scene_membership
        if previous == key:
            return
        if previous is not None:
            group = self.scene_members[previous]
            group.remove(s)
            if not group:
                del self.scene_members[previous]
        if key is not None:
            self.scene_members.setdefault(key,set()).add(s)
            s.scene_visit = object()
        else:
            s.scene_visit = None
            s.scene_presence_snapshot = None
            s.scene_presence_ping_deadlines = ()
        s.scene_membership=key
        s.world_view = None

    def _discard_pending(self):
        for peer in self.pending_publish:
            peer.responses.clear()
            peer.sequence=peer.response_sequence
        self.pending_publish.clear()

    def _publish_pending(self):
        while self.pending_publish:
            peer=self.pending_publish.pop()
            if peer.running:
                peer.publish()

    def _movement(self,s,rec):
        pos = rec.pos if rec.HasField("pos") else None
        rot = rec.rot if rec.HasField("rot") else None
        # The retail recorder omits the outer pose when the batch ends with a
        # stationary sample. Only type 1 carries movement; actions and idle
        # placeholders can contain unrelated vectors, including zero.
        if pos is None or rot is None:
            for sample in reversed(rec.data_lst):
                if sample.sync_type != 1 or sample.is_static:
                    continue
                if pos is None and sample.HasField("pos"):
                    pos = sample.pos
                if rot is None and sample.HasField("rot"):
                    rot = sample.rot
                if pos is not None and rot is not None:
                    break
        if pos is None and rot is None:
            return
        dungeon = s.dungeon[0]
        lead = s.dungeon_lead if dungeon else s.scene_player.team.char1
        position, rotation = lead.pos, lead.rot
        if pos is not None:
            position.CopyFrom(pos)
        if rot is not None:
            rotation.CopyFrom(rot)
        if dungeon:
            pending, scene, visit = self.pending_dungeon_poses, dungeon, s.dungeon_visit
        else:
            pending, scene, visit = self.pending_poses, s.scene_id, None
        # Keep a snapshot independent of the live actor. The scene-entry code also
        # reads its position; either consumer can outlive a character replacement.
        snapshot = s.pose_checkpoint
        if snapshot is None or snapshot.scene != scene or snapshot.visit != visit:
            snapshot = _PoseCheckpoint(s.player_id, scene, visit)
            s.pose_checkpoint = snapshot
            if not dungeon:
                s.pos[scene] = snapshot.position
        pending[s.player_id] = snapshot
        snapshot.position.CopyFrom(position)
        snapshot.rotation.CopyFrom(rotation)

    def _flush_poses(self,player_id=None):
        # Callers hold storage. Only take scene long enough to freeze the poses:
        # the next recorder batch can arrive during the periodic disk write.
        with self.scene_lock:
            groups = self.pending_poses, self.pending_dungeon_poses
            if not any(groups):
                return
            batches = groups if player_id is None else tuple(
                {player_id: group[player_id]} if player_id in group else {} for group in groups)
            rows = [[pose.parameters() for pose in batch.values()] for batch in batches]
            if player_id is None:
                self.pending_poses, self.pending_dungeon_poses = {}, {}
            else:
                for group in groups:
                    group.pop(player_id, None)
        try:
            with db.conn:
                if rows[0]:
                    db.conn.executemany("INSERT OR REPLACE INTO private_poses VALUES(?,?,?,?)", rows[0])
                if rows[1]:
                    db.conn.executemany("UPDATE private_dungeon_poses SET pos=?,rot=? WHERE player=? AND dungeon=? AND visit=?", rows[1])
        except BaseException:
            with self.scene_lock:
                for pending, failed in zip((self.pending_poses, self.pending_dungeon_poses), batches):
                    for player, pose in failed.items():
                        pending.setdefault(player, pose)
            raise

    def _broadcast_scene(self,key,msg_id,notice,*,room_team=None,prepare_movement=False,wire_ready=False,exclude=None):
        recipients=self.scene_members.get(key)
        if not recipients:
            return
        wire = notice if wire_ready else realm_uids.outgoing(notice)
        data=wire.SerializeToString()
        broadcast=broadcast_frames(msg_id,data) if len(recipients)>=4 else None
        legacy = None
        legacy_frames = None
        if any(not getattr(peer, "restored_roster", False) for peer in recipients):
            from private_roster_view import legacy_scene
            projected = legacy_scene(wire, msg_id)
            if projected is not wire:
                legacy = projected.SerializeToString()
                if broadcast is not None:
                    legacy_frames = broadcast_frames(msg_id, legacy)
        if (prepare_movement and room_team is None and exclude is None and broadcast is not None
                and (legacy is None or legacy_frames is not None) and not any(peer.responses for peer in recipients)):
            if legacy is None:
                return [(peer, broadcast(peer.sequence)) for peer in recipients if peer.running]
            # Both roster views must validate before movement advances any sequence or publishes.
            return [(peer, (broadcast if getattr(peer, "restored_roster", False) else legacy_frames)(peer.sequence))
                    for peer in recipients if peer.running]
        for peer in recipients:
            if peer is not exclude and peer.running and (room_team is None or getattr(peer,"mp_room_team",0)==room_team):
                if legacy is not None and not getattr(peer, "restored_roster", False):
                    peer.send(msg_id, legacy, 0, is_bin=True, broadcast=legacy_frames)
                else:
                    peer.send(msg_id,data,0,is_bin=True,broadcast=broadcast)

    def _drain_scene_events(self, *, prepare_movement=False):
        for sid,channels in scene_data._scene_action.items():
            for channel,events in channels.items():
                for notice in events:
                    self._broadcast_scene((sid,channel),MsgId.ServerSceneSyncDataNotice,notice)
        scene_data._scene_action.clear()
        # A single public movement with no staged replies can validate its whole
        # fan-out before publishing. Other callers stage notifications for commit.
        prepare_movement = prepare_movement and not self.pending_publish and len(scene_data._rec_list) == 1
        movement_frames = None
        to_wire = realm_uids.wire_uid
        for sid,ch in scene_data._rec_list:
            channels=scene_data._scene[sid]
            changed=channels.pop(ch)
            if not channels:
                del scene_data._scene[sid]
            notice=pb.PlayerSceneSyncDataNotice(status=pb.StatusCode_OK)
            for pid,record in changed.items():
                item=notice.data.add();item.player_id=to_wire(pid);item.data.add().CopyFrom(record)
            movement_frames = self._broadcast_scene((sid,ch),MsgId.PlayerSceneSyncDataNotice,notice,
                                                   prepare_movement=prepare_movement,wire_ready=True)
        scene_data._rec_list.clear()
        return movement_frames

    def _reclaim_departed(self, pid):
        if pid not in self.pending_reclaims:
            return
        from private_channels import reclaim
        try:
            with db.conn:
                updates = reclaim(pid, self.pending_reclaims[pid], notify_peers=True)
        except BaseException:
            self._discard_pending()
            raise
        for callback, args in updates:
            callback(*args)
        del self.pending_reclaims[pid]
        self._publish_pending()

    def _leave(self,s):
        with self.lock:
            s.running=False
            previous=s.scene_membership
            from private_vehicle_seats import depart as leave_vehicle
            leave_vehicle(s)
            from private_channels import HOME, held_furniture, vacate_held
            if previous and previous[0] == HOME:
                try:
                    held = held_furniture(s.player_id)
                    if held:
                        for callback, args in vacate_held(s, *held):
                            callback(*args)
                except sqlite3.Error:
                    _log.exception("Could not read disconnected player's held furniture")
            self._index_scene(s,None)
            self.pending_publish.discard(s)
            if self.active.get(s.slot) is s:
                self.active.pop(s.slot)
                self.slot_available.notify_all()
            scene_data.unregister_session(s)
            purged = bool(getattr(s, "purged", False))
            if purged:
                self.pending_poses.pop(s.player_id, None)
                self.pending_dungeon_poses.pop(s.player_id, None)
                self.pending_reclaims.pop(s.player_id, None)
            else:
                try:
                    self._flush_poses(s.player_id)
                except sqlite3.Error:
                    _log.exception("Could not checkpoint disconnected player's pose, will retry")
            if s.logged_in:
                from private_referrals import touch
                import private_shop
                try:
                    with db.conn:
                        if not purged and s.last_activity_at:
                            touch(s.player_id,private_shop.now(),False)
                        self.gomoku.depart(s.player_id)
                        if not self.closing.is_set():
                            from private_mp_rooms import disconnected as leave_mp_room
                            leave_mp_room(s,previous)
                except sqlite3.Error:
                    _log.exception("Could not save referral logout time")
                from private_channels import is_public
                channel=previous[1] if previous is not None else s.channel_id
                if is_public(s.realm_rules,channel):
                    self.pending_reclaims[s.player_id]=channel
                    try:
                        self._reclaim_departed(s.player_id)
                    except Exception:
                        if purged:
                            self.pending_reclaims.pop(s.player_id, None)
                        _log.exception("Could not reclaim disconnected player's furniture, will retry")
            if previous is not None and not self.closing.is_set():
                notice=pb.ServerSceneSyncDataNotice(status=pb.StatusCode_OK)
                entry=notice.data.add(player_id=s.player_id)
                entry.server_data.add(action_type=pb.SceneActionType_LEAVE)
                self._broadcast_scene(previous,MsgId.ServerSceneSyncDataNotice,notice)
            self._publish_pending()

    def stop(self):
        if self.listener is None:return
        self.closing.set()
        if self.world is not None:
            self.world.close()
        self.listener.shutdown()
        # Idle readers on Winsock can stay in select while a backpressured writer
        # owns a duplicate handle. Wake both ends before joining connection workers.
        with self.scene_lock:
            sessions = tuple(self.active.values())
        for session in sessions:
            session.disconnect()
        with self.connections_lock:
            for sock in list(self.connections):
                try:sock.shutdown(socket.SHUT_RDWR)
                except OSError:pass
                # Winsock select on a socket with a receive timeout wakes on close.
                sock.close()
        self.listener.server_close()
        self.thread.join()
        self.maintenance_thread.join()
        self.maintenance_thread = None
        if self.performance is not None:
            self.performance.report(final=True)
        if self.inventory_readers is not None:
            self.inventory_readers.close()
            self.inventory_readers = None
        if self.senders is not None:
            self.senders.close()
            self.senders = None
        with self.lock, ExitStack() as cleanup:
            cleanup.callback(_runtime_owner.release)
            cleanup.callback(setattr,self,"listener",None)
            cleanup.callback(setattr,self,"thread",None)
            cleanup.callback(setattr,db,"conn",None)
            cleanup.callback(db.conn.close)
            cleanup.callback(setattr,self,"chat_history_readers",None)
            cleanup.callback(setattr,self,"readers",None)
            cleanup.callback(self.readers.close)
            cleanup.callback(db.db._executor.shutdown,wait=True,cancel_futures=True)
            scene_data.clear_sessions();scene_data._scene.clear()
            scene_data._scene_action.clear();scene_data._rec_list.clear()
            self.scene_members.clear()
            self.pending_publish.clear()
            self._flush_poses()
            for pid in tuple(self.pending_reclaims):
                self._reclaim_departed(pid)
            db.conn.commit()
