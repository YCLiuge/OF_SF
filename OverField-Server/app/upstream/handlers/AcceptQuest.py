from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId
from proto import net_pb2 as pb
from private_first_quest import STEPS as FIRST, accept as accept_first, saved
from private_story_entry import accept as accept_second
from private_story_catalog import accept
from private_panel_quests import accept as accept_panel
from private_extra_story_rewards import accept as accept_extra, catalog as extra_catalog


@packet_handler(MsgId.AcceptQuestReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        req = pb.AcceptQuestReq.FromString(data)
        rsp = pb.AcceptQuestRsp()
        if req.quest_type == pb.EQuestType_MainQuest and req.quest_id == 1000002:
            return accept_second(session, packet_id)
        if req.quest_type == pb.EQuestType_MainQuest and req.quest_id == 1000001:
            if session.scene_id != 100 or saved(session.player_id,FIRST[0]):
                return accept_first(session,packet_id)
            rsp.status = pb.StatusCode_BAD_REQ
        elif req.quest_type == pb.EQuestType_ExtraQuest or (
                req.quest_type == pb.EQuestType_None and req.quest_id in extra_catalog()[0]):
            rsp.status = accept_extra(session, req, rsp)
        elif req.quest_type == pb.EQuestType_None:
            rsp.status = accept_panel(session, req, rsp)
        else:
            rsp.status = accept(session,req,rsp)
        session.send(MsgId.AcceptQuestRsp,rsp,packet_id)
