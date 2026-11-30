from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from proto import net_pb2 as pb
from private_chat import PreparedHistory, history


@packet_handler(MsgId.PrivateChatMsgRecordReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        prepared = data if isinstance(data, PreparedHistory) else None
        peer = prepared.peer if prepared is not None else pb.PrivateChatMsgRecordReq.FromString(data).target_player_id
        rsp = history(session, peer, prepared)
        session.send(MsgId.PrivateChatMsgRecordRsp, rsp, packet_id, is_bin=isinstance(rsp, bytes))
