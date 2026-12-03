from network.msg_id import MsgId
from network.packet_handler import PacketHandler, packet_handler
from proto import net_pb2 as pb
from private_tutorial_recruit import claim_story
from private_story_catalog import claim, refresh_skipped_reward
from private_extra_story_rewards import claim as claim_extra


@packet_handler(MsgId.ClaimQuestRewardReq)
class Handler(PacketHandler):
    def handle(self, session, data, packet_id):
        req = pb.ClaimQuestRewardReq.FromString(data)
        rsp = pb.ClaimQuestRewardRsp()
        operation = claim_story if req.quest_id == 1000001 else claim
        if req.quest_type == pb.EQuestType_DailyQuest:
            from private_part_time import claim as operation
        elif req.quest_type == pb.EQuestType_RandomEventQuest:
            from private_bless_tasks import claim as operation
        elif req.quest_type == pb.EQuestType_ExtraQuest:
            operation = claim_extra
        elif req.quest_type in (pb.EQuestType_None, pb.EQuestType_DelegateQuest):
            from private_panel_quests import claim as claim_commission, delegates
            if req.quest_id in delegates():
                operation = claim_commission
        rsp.status = operation(session,req,rsp)
        if req.quest_type == pb.EQuestType_MainQuest and rsp.status == pb.StatusCode_REPEAT_GET_REWARD:
            rsp.status = refresh_skipped_reward(session, req.quest_id, rsp)
        session.send(MsgId.ClaimQuestRewardRsp,rsp,packet_id)
