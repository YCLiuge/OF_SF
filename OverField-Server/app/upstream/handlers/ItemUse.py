from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from private_events import use_potion
from private_gifts import open_box
from private_request import cached_mutation
from proto import net_pb2 as pb
from utils.res_loader import res


@packet_handler(MsgId.ItemUseReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = pb.ItemUseReq.FromString(data)
        if req.num:
            tag = res.index("Item", "item").get(req.item_id, {}).get("new_bag_item_tag")
            if tag in (pb.EBagItemTag_Food, pb.EBagItemTag_Agentia):
                from private_consumables import use
                return cached_mutation(session, "ItemUse", data, packet_id, use)
            if tag in (pb.EBagItemTag_MonthlyCard, pb.EBagItemTag_BattlePassCard):
                from private_activation_cards import activate
                return cached_mutation(session, "ItemUse", data, packet_id, activate)
            if tag == pb.EBagItemTag_PetGrid:
                from private_pets import expand
                return cached_mutation(session, "ItemUse", data, packet_id, expand)
            if tag in (pb.EBagItemTag_Vitality, pb.EBagItemTag_Energy):
                return cached_mutation(session, "ItemUse", data, packet_id, use_potion)
            if req.item_id in res.index("GiftBag", "gift_bag"):
                return cached_mutation(session, "ItemUse", data, packet_id, open_box)
        # Only GiftBag links an inventory item to a reward pool. Material IDs
        # can coincide with unrelated pool IDs, including Boss Rush alloy 650.
        reply = pb.ItemUseRsp(status=pb.StatusCode_BAD_REQ)
        session.send(MsgId.ItemUseRsp, reply, packet_id)
