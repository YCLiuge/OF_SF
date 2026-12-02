from functools import partial
from hashlib import blake2s

from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_request import PreparedMutation, cached_mutation
import private_shop as shop
from private_turntable import active_wheel, draw, send
from proto import net_pb2 as pb
from realm_event_cycles import scope


@packet_handler(MsgId.ActivityTurntableDrawReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        request = pb.ActivityTurntableDrawReq.FromString(data)
        instant = shop.now()
        activity, status = active_wheel(request.activity_id, instant)
        operation = partial(draw, activity=activity, status=status, instant=instant)
        prepared = PreparedMutation(request, blake2s(data).digest() if packet_id else b"")
        key = scope(activity) if activity else None
        reply = cached_mutation(session, "ActivityTurntableDraw", prepared, packet_id, operation, context=(key,))
        if reply.status == pb.StatusCode_OK:
            # The retail client locally decrements the slots in the response.
            # Send the absolute counts afterwards, including on a replay.
            send(session, (activity,))
