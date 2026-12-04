from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId
from proto import net_pb2 as pb
from private_bottle_intro import in_tutorial, panel_items
from private_collection_queries import owned_ids
from private_channels import occupied
from private_request import set_after_commit
from private_warehouse import inventory_notices, send_ready_snapshot


@packet_handler(MsgId.GetCollectItemIdsReq)
class Handler(PacketHandler):
    def handle(self,session,data,packet_id):
        req=pb.GetCollectItemIdsReq.FromString(data)
        rsp=pb.GetCollectItemIdsRsp()
        warehouse = None
        hidden_items = panel_items() if in_tutorial(session) else ()
        if getattr(session, "warehouse_sync_phase", None) == "awaiting_collection":
            if getattr(session, "furniture_unlock_pending", False):
                # The first in-scene ping opens the decorator after the HUD initializes.
                set_after_commit(session, "warehouse_sync_phase", "awaiting_hud")
            else:
                warehouse = inventory_notices(session.player_id, occupied=occupied(session.player_id),
                                              hidden_items=hidden_items)
        rsp.status=owned_ids(session,req,rsp,warehouse=warehouse,hidden_items=hidden_items)
        session.send(MsgId.GetCollectItemIdsRsp,rsp,packet_id)
        if warehouse is not None:
            send_ready_snapshot(session, warehouse)
