"""Return local gameplay settings using the v3 GetArchiveInfo contract."""
from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from proto.net_pb2 import GetArchiveInfoReq, GetArchiveInfoRsp, StatusCode
from private_archive import get_value


@packet_handler(MsgId.GetArchiveInfoReq)
class Handler(PacketHandler):
    @staticmethod
    def response(player, data, reader=None):
        request = GetArchiveInfoReq.FromString(data)
        response = GetArchiveInfoRsp(status=StatusCode.StatusCode_OK)
        try:
            response.value = get_value(player, request.key, reader)
            response.key = request.key
        except ValueError:
            response.status = StatusCode.StatusCode_FAIL
        return response

    def handle(self, session, data, packet_id):
        session.send(MsgId.GetArchiveInfoRsp, self.response(session.player_id, data), packet_id)
