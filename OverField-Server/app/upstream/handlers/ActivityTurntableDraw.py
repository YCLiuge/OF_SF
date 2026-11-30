from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_request import cached_mutation
from private_turntable import draw, send_after_draw
from proto import net_pb2 as pb


@packet_handler(MsgId.ActivityTurntableDrawReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        reply = cached_mutation(session, "ActivityTurntableDraw", data, packet_id, draw)
        if reply.status == pb.StatusCode_OK:
            # The retail client locally decrements the slots in the response.
            # Send the absolute counts afterwards, including on a replay.
            send_after_draw(session, reply.activity_id)
