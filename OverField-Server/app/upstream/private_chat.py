"""Persist the native nearby, world and private chat channels on the selected realm."""
from collections import OrderedDict
from contextlib import contextmanager
import re
import sqlite3
from threading import Lock
import time
from typing import NamedTuple

from google.protobuf.message import DecodeError

import realm_uids
from local_game_wire import MAX_BODY, broadcast_frames
from network.msg_id import MsgId
from proto import net_pb2 as pb
from server.scene_data import channel_members, online_session
from utils import db
from utils.res_loader import res
from private_chat_text import message_text
from private_entitlements import CHAT_EMOTES_WITHOUT_SPRITES
from private_friends import peer_exists,state

NEAR,WORLD,DM=pb.ChatChannel_Default,pb.ChatChannel_ChatRoom,pb.ChatChannel_Private
_PREFETCH_MESSAGE_LIMIT = 100
_PREFETCH_ROW_BYTES = 2 * 1024
_RECENT_HISTORY_KEYS = 16
_CACHED_HISTORIES = 16
_CACHED_RESPONSE_BYTES = 64 * 1024
_TRANSCRIPT = """FROM private_chat_messages WHERE kind=? AND room=? AND subroom=?
                  ORDER BY seq DESC LIMIT ?"""


class PreparedHistory(NamedTuple):
    peer: int
    limit: int
    latest: int | None
    uid_revision: int
    payload: bytes


class HistoryReaders:
    """Bound the read connections and responses waiting to enter gameplay."""

    def __init__(self, readers):
        self._readers = readers
        self._cache = OrderedDict()
        self._recent = OrderedDict()
        self._cache_lock = Lock()

    @contextmanager
    def prepare(self, player, body):
        with self._readers.borrow() as reader:
            prepared = body
            if reader is not None:
                try:
                    prepared = self._prepare_history(reader, player, body)
                except (sqlite3.Error, DecodeError):
                    pass  # Let the transactional handler report errors in its normal order.
            if prepared is not body:
                yield prepared
                return
        yield body

    def _prepare_history(self, reader, player, body):
        peer = pb.PrivateChatMsgRecordReq.FromString(body).target_player_id
        limit = global_value("ChatMsgRecordLimit")
        if not peer or player == peer or not 0 < limit <= _PREFETCH_MESSAGE_LIMIT:
            return body
        key = _dm_key(player, peer)
        cache_key = (key, limit)
        with self._cache_lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                self._cache.move_to_end(cache_key)
            elif cache_key not in self._recent:
                # Require a repeated access before speculatively reading a cold pair.
                self._recent[cache_key] = None
                if len(self._recent) > _RECENT_HISTORY_KEYS:
                    self._recent.popitem(last=False)
                return body
            else:
                self._recent.move_to_end(cache_key)
        revision = realm_uids.outgoing_revision()
        if cached is not None and cached.uid_revision == revision and cached.latest == _latest_sequence(reader, key):
            # The pair shares a transcript. Each request still names its own recipient.
            return cached if cached.peer == peer else cached._replace(peer=peer)

        rows = reader.execute("SELECT seq, CASE WHEN length(body)<=? THEN body END " + _TRANSCRIPT,
                              (_PREFETCH_ROW_BYTES, *key, limit)).fetchall()
        if any(raw is None for _, raw in rows):
            return body
        # The rows and their latest sequence come from the same SQLite snapshot.
        latest = rows[0][0] if rows else None
        response = pb.PrivateChatMsgRecordRsp(status=pb.StatusCode_OK, msg_record=_decode_transcript(rows))
        payload = realm_uids.outgoing(response).SerializeToString()
        prepared = PreparedHistory(peer, limit, latest, revision, payload)
        if rows and len(payload) <= _CACHED_RESPONSE_BYTES:
            with self._cache_lock:
                self._cache[cache_key] = prepared
                self._cache.move_to_end(cache_key)
                if len(self._cache) > _CACHED_HISTORIES:
                    self._cache.popitem(last=False)
        return prepared


def now():
    return time.time_ns()//1_000_000


def setup():
    db.conn.executescript("""
        CREATE TABLE IF NOT EXISTS private_chat_messages(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, kind INTEGER NOT NULL, room INTEGER NOT NULL, subroom INTEGER NOT NULL,
            author INTEGER NOT NULL, sent INTEGER NOT NULL, body BLOB NOT NULL);
        CREATE INDEX IF NOT EXISTS private_chat_room ON private_chat_messages(kind,room,subroom,seq);
        CREATE INDEX IF NOT EXISTS private_chat_author ON private_chat_messages(author,kind,sent);
        CREATE TABLE IF NOT EXISTS private_chat_contacts(
            player INTEGER NOT NULL, peer INTEGER NOT NULL, newest INTEGER NOT NULL, read_to INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(player,peer));
        CREATE INDEX IF NOT EXISTS private_chat_recent_contacts
            ON private_chat_contacts(player,newest DESC,peer,read_to);
    """)
    # Early private builds split nearby history by (scene, channel). Both map to the same actual channel.
    db.conn.execute("UPDATE private_chat_messages SET room=subroom,subroom=0 WHERE kind=? AND room>0 AND subroom>0",(NEAR,))
    db.conn.commit()


def global_value(key):
    return int(res.index("GlobalConfig","config","key")[key]["values"][0])


def nearby(session):
    return (NEAR,session.channel_id,0)


def _transcript_rows(conn, key, limit):
    return conn.execute("SELECT seq,body " + _TRANSCRIPT, (*key, limit)).fetchall()


_INLINE_EMOTE = re.compile(r"\[em:([0-9]{1,10})(?::[0-9a-fA-F]+)?\]")


def _missing_sprite_text(emote):
    return CHAT_EMOTES_WITHOUT_SPRITES[emote] or "[此版本无表情图片]"


def _display_inline_emote(match):
    emote = int(match[1])
    if emote not in CHAT_EMOTES_WITHOUT_SPRITES:
        return match[0]
    return _missing_sprite_text(emote)


def _display_message(msg):
    if "[em:" in msg.text:
        msg.text = _INLINE_EMOTE.sub(_display_inline_emote, msg.text)
    if msg.expression in CHAT_EMOTES_WITHOUT_SPRITES:
        if not msg.text:
            msg.text = _missing_sprite_text(msg.expression)
        msg.ClearField("expression")
    return msg


def _decode_transcript(rows):
    return [_display_message(pb.ChatMsgData.FromString(body)) for _, body in rows]


def transcript(key,newest=False):
    rows = _transcript_rows(db.conn, key, global_value("ChatMsgRecordLimit"))
    if not newest:
        rows.reverse()
    return _decode_transcript(rows)


def _dm_key(player, peer):
    return (DM, *sorted((player, peer)))


def _latest_sequence(conn, key):
    row = conn.execute("SELECT seq " + _TRANSCRIPT, (*key, 1)).fetchone()
    return row[0] if row else None


def public_history(session,key):
    notice=pb.ChatMsgRecordInitNotice(status=pb.StatusCode_OK,type=key[0],msg=transcript(key))
    session.send(MsgId.ChatMsgRecordInitNotice,notice,0)


def nearby_history(session):
    public_history(session,nearby(session))


def bounds(session):
    rules=getattr(session,"realm_rules",None)
    return (rules.world_min,rules.world_max) if rules else (1,9999)


def login(session,packet_id):
    lo,hi=bounds(session)
    row=db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='chat' AND k='world'",(session.player_id,)).fetchone()
    session.chat_channel_id=row[0] if row and lo<=row[0]<=hi else lo
    session.send(MsgId.ChangeChatChannelRsp,pb.ChangeChatChannelRsp(status=pb.StatusCode_OK,channel_id=session.chat_channel_id),packet_id)
    nearby_history(session)
    public_history(session,(WORLD,session.chat_channel_id,0))
    # A DM conversation is only ever initialized for one of its two participants.
    offline=pb.PrivateChatOfflineNotice(status=pb.StatusCode_OK)
    result=db.conn.execute("""SELECT c.peer,p.player_name,p.head,p.avatar_frame,c.newest>c.read_to
        FROM private_chat_contacts AS c JOIN players AS p ON p.player_id=c.peer WHERE c.player=? ORDER BY c.newest DESC LIMIT ?""",
        (session.player_id,global_value("ChatMsgRecordLimit")))
    for peer,name,head,frame,unread in result:
        offline.offline_msg.add(player_id=peer,name=name,head=head,avatar_frame=frame,is_new_msg=bool(unread))
    if offline.offline_msg:
        session.send(MsgId.PrivateChatOfflineNotice,offline,0)


def switch(session,req,packet_id):
    lo,hi=bounds(session)
    if not lo<=req.channel_id<=hi:
        response=pb.ChangeChatChannelRsp(status=pb.StatusCode_CHAT_CHANNEL_NOT_EXIST,channel_id=session.chat_channel_id)
        session.send(MsgId.ChangeChatChannelRsp,response,packet_id)
        return
    session.chat_channel_id=req.channel_id
    db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'chat','world',?)",(session.player_id,req.channel_id))
    session.send(MsgId.ChangeChatChannelRsp,pb.ChangeChatChannelRsp(status=pb.StatusCode_OK,channel_id=req.channel_id),packet_id)
    public_history(session,(WORLD,req.channel_id,0))


def unread(player,peer,seq,read):
    db.conn.execute("""INSERT INTO private_chat_contacts VALUES(?,?,?,?) ON CONFLICT(player,peer)
        DO UPDATE SET newest=excluded.newest, read_to=MAX(private_chat_contacts.read_to,excluded.read_to)""",
        (player,peer,seq,seq if read else 0))


def history(session, peer, prepared=None):
    player = session.player_id
    if not peer or player == peer:
        return pb.PrivateChatMsgRecordRsp(status=pb.StatusCode_PLAYER_NOT_FOUND)
    key = _dm_key(player, peer)
    # Validate the committed transcript, recipient identity and receipt together. A
    # repeated read needs no write transaction, even while other players are writing.
    state = db.conn.execute("""SELECT c.newest<>c.read_to, (SELECT seq FROM private_chat_messages
            WHERE kind=? AND room=? AND subroom=? ORDER BY seq DESC LIMIT 1)
        FROM private_slots s JOIN players p ON p.player_id=s.player_id
        LEFT JOIN private_chat_contacts c ON c.player=? AND c.peer=s.player_id
        WHERE s.player_id=?""", (*key, player, peer)).fetchone()
    if state is None:
        return pb.PrivateChatMsgRecordRsp(status=pb.StatusCode_PLAYER_NOT_FOUND)
    unread, latest = state
    if (prepared is not None and prepared.limit == global_value("ChatMsgRecordLimit")
            and prepared.latest == latest and prepared.uid_revision == realm_uids.outgoing_revision()):
        response = prepared.payload
    else:
        response = pb.PrivateChatMsgRecordRsp(status=pb.StatusCode_OK, msg_record=transcript(key, newest=True))
    if unread:
        db.conn.execute("UPDATE private_chat_contacts SET read_to=newest WHERE player=? AND peer=? AND read_to<>newest",
                        (player, peer))
    return response


def expression_ok(player,emotion):
    row=res.index("Chat","chat_emotion").get(emotion)
    if not row:return False
    if row.get("is_show"):return True
    if not row.get("achieve_condition_i_d"):return False
    source=db.get_achieve(player,row["achieve_condition_i_d"])
    cfg=res.index("Achieve","achieve").get(row["achieve_condition_i_d"],{})
    return bool(source and pb.Achieve.FromString(source).count>=cfg.get("count_param",1))


class PreparedText(NamedTuple):
    kind: int
    peer: int
    text: str | None


class TextResult(NamedTuple):
    response: pb.SendChatMsgRsp
    recipients: tuple = ()
    notice_body: bytes = b""


def prepare_text(session, body):
    """Parse and filter ordinary text against this connection's immutable credential guard."""
    from private_gm import chat_command
    try:
        req = pb.SendChatMsgReq.FromString(body)
    except DecodeError:
        return None  # Preserve the handler's action-challenge and decoding order.
    if (req.expression or req.type not in (NEAR, WORLD, DM) or
            req.text.lstrip().startswith("/") or chat_command(req.text)):
        return None
    return PreparedText(req.type, req.player_id, message_text(req.text, getattr(session, "chat_guard", None), single_line=True))


def _rejected(code):
    return TextResult(pb.SendChatMsgRsp(status=code))


def _append(session, kind, peer, text, expression):
    player = session.player_id
    if kind not in (NEAR, WORLD, DM) or text is None or not text and not expression:
        return _rejected(pb.StatusCode_BAD_REQ)
    if expression and not expression_ok(player, expression):
        return _rejected(pb.StatusCode_CFG_NOT_FOUND)
    if kind==DM:
        if not peer or peer==player or not peer_exists(peer):
            return _rejected(pb.StatusCode_PLAYER_NOT_FOUND)
        if pb.FriendStatus_BLACK in (state(player,peer),state(peer,player)):
            return _rejected(pb.StatusCode_FRIEND_BLACK)
        key=_dm_key(player,peer)
    else:
        key=nearby(session) if kind==NEAR else (WORLD,session.chat_channel_id,0)
    sent=now()
    cfg=next(row for row in res["Chat"]["chat"]["datas"] if row.get("new_channel_type",0)==kind)
    last=db.conn.execute("SELECT MAX(sent) FROM private_chat_messages WHERE author=? AND kind=?",(player,kind)).fetchone()[0]
    if last and sent-last<cfg.get("interval_seconds",0)*1000:
        return _rejected(pb.StatusCode_BAD_REQ)
    if cfg.get("enabled_repeatting") and cfg.get("repeated_times"):
        recent=db.conn.execute("""SELECT body FROM private_chat_messages WHERE author=? AND kind=? AND room=? AND subroom=? AND sent>=?
            ORDER BY seq DESC LIMIT ?""",(player,*key,sent-cfg["repeated_time"]*1000,global_value("ChatMsgRecordLimit")))
        matching=0
        for (raw,) in recent:
            prev=pb.ChatMsgData.FromString(raw)
            if (prev.text,prev.expression)==(text,expression):matching+=1
        if matching>=cfg["repeated_times"]:return _rejected(pb.StatusCode_BAD_REQ)
    name,head,badge,frame=db.get_players_info(player,"player_name,head,team_leader_badge,avatar_frame")
    msg=pb.ChatMsgData(player_id=player,name=name,head=head,badge=badge,avatar_frame=frame,text=text,expression=expression,send_time=sent)
    if expression:
        from private_bless_tasks import record as prayer
        prayer(session,74,only=522001)
    seq=db.conn.execute("INSERT INTO private_chat_messages(kind,room,subroom,author,sent,body) VALUES(?,?,?,?,?,?)",
                        (*key,player,sent,msg.SerializeToString())).lastrowid
    limit=global_value("ChatMsgRecordLimit")
    db.conn.execute("""DELETE FROM private_chat_messages WHERE kind=? AND room=? AND subroom=? AND seq<=(
        SELECT seq FROM private_chat_messages WHERE kind=? AND room=? AND subroom=? ORDER BY seq DESC LIMIT 1 OFFSET ?)""",
        (*key,*key,limit))
    if kind==DM:
        unread(player,peer,seq,True)
        unread(peer,player,seq,False)
    # The stored expression above also drives the original duplicate and unlock rules.
    # Adapt only the client-facing message, including the sender's response text.
    _display_message(msg)
    notice=pb.ChatMsgNotice(status=pb.StatusCode_OK,type=kind,msg=msg)
    if kind == DM:
        target = online_session(peer)
        recipients = (target,) if target is not None else ()
    else:
        recipients = tuple(s for s in channel_members(key[1], world=kind == WORLD) if s is not session)
    wire = b""
    if recipients:
        wire = realm_uids.outgoing(notice).SerializeToString()
        if len(wire) > MAX_BODY:
            # Old saves can contain invalid profile strings. The append must still roll back.
            raise ValueError("response too large")
    return TextResult(pb.SendChatMsgRsp(status=pb.StatusCode_OK, text=msg.text), recipients, wire)


def append_text(session, prepared):
    """Write one plain message in the caller's transaction. Publication follows commit."""
    return _append(session, prepared.kind, prepared.peer, prepared.text, 0)


def _stage_notice(result):
    msg_id = MsgId.ChatMsgNotice
    frames = broadcast_frames(msg_id, result.notice_body) if len(result.recipients) > 1 else None
    for destination in result.recipients:
        destination.send(msg_id, result.notice_body, 0, is_bin=True, broadcast=frames)


def stage_text(session, packet_id, result):
    _stage_notice(result)
    session.send(MsgId.SendChatMsgRsp, result.response, packet_id)


def send(session, req, rsp):
    if req.type not in (NEAR, WORLD, DM):
        return pb.StatusCode_BAD_REQ
    text = message_text(req.text, getattr(session, "chat_guard", None), single_line=True)
    result = _append(session, req.type, req.player_id, text, req.expression)
    _stage_notice(result)
    rsp.CopyFrom(result.response)
    return rsp.status
