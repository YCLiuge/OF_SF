"""Restore canonical private gameplay identifiers after removing free-form client fields."""
from collections import deque
from threading import Lock

from proto import net_pb2 as pb
from social_query import search_key


class SocialGameFields:
    def __init__(self):
        self.rifts=deque(maxlen=512)
        self.lock=Lock()

    def observe(self,msg):
        if isinstance(msg,pb.SelfIntervalInitRsp):
            rows=(msg.interval,) if msg.is_start and msg.HasField("interval") else ()
        elif isinstance(msg,pb.FriendIntervalInitRsp):
            rows=(*msg.friend_infos,*msg.join_infos)
        else:
            return
        if msg.status!=pb.StatusCode_OK:
            return
        with self.lock:
            for row in rows:
                key=(row.player_id,str(row.create_time))
                if row.player_id and row.create_time>0 and key not in self.rifts:
                    self.rifts.append(key)

    def outgoing(self,msg,clean,guard=None):
        if isinstance(msg,(pb.UploadPhotoShareReq,pb.ChangePhotoShareTitleReq,pb.PhotoShareSearchReq)):
            from player_photo_fields import prepare
            try:
                prepare(msg,clean,guard)
            except ValueError:
                return False
            return True
        if isinstance(msg,pb.SendChatMsgReq):
            from private_chat_text import message_text
            text=message_text(msg.text,guard,single_line=True)
            if text is None:
                return False
            clean(msg)
            msg.text=text
        elif isinstance(msg, pb.ChangeSignReq):
            from private_chat_text import profile_signature
            signature = profile_signature(msg.sign,guard=guard)
            if signature is None:
                return False
            clean(msg)
            msg.sign = signature
        elif isinstance(msg,pb.GmCodeReq):
            from private_chat_text import chat_text
            value=chat_text(msg.param)
            if not value or guard is not None and not guard.allows(value):
                return False
            clean(msg)
            msg.param=value
        elif isinstance(msg, pb.UseRedemptionCodeReq):
            from private_chat_text import chat_text
            from realm_codes import normalize
            entered = chat_text(msg.code)
            if entered is None or (guard is not None and not guard.allows(entered)):
                return False
            try:
                code = normalize(entered)
            except ValueError:
                return False
            if guard is not None and not guard.allows(code):
                return False
            clean(msg)
            msg.code = code
        elif isinstance(msg,pb.FriendSearchReq):
            value=search_key(msg.search_args)
            clean(msg)
            msg.search_args=value
        elif isinstance(msg,pb.ChangeNickNameReq):
            from player_birthday import normalize
            from local_identity import _name
            try:
                name,_=_name(msg.nick_name)
                birthday=normalize(msg.birthday) if msg.birthday else ""
            except ValueError:
                name,birthday="",""
            clean(msg)
            if guard is not None and (not guard.allows(name) or not guard.allows(birthday)):
                return False
            msg.nick_name,msg.birthday=name,birthday
        elif isinstance(msg,(pb.IntervalJoinReq,pb.IntervalRewardReq)):
            key=(msg.friend_id,msg.interval_param)
            clean(msg)
            with self.lock:
                if key in self.rifts:
                    msg.interval_param=key[1]
        else:
            clean(msg)
