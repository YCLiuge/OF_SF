from functools import partial

from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_crafts import save_pack
from private_request import cached_mutation
from private_social_profile import gift, gift_count


@packet_handler(MsgId.UseItemFriendIntimacyReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        spent = []
        reply = cached_mutation(session, "UseItemFriendIntimacy", data, packet_id, partial(gift, spent=spent))
        # The gift dialog redraws on inventory changes using the friendship value in the reply.
        for costs, daily_count in spent:
            save_pack(session, costs)
            gift_count(session, daily_count)
        return reply
