from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId

from proto.net_pb2 import (
    ChangeSceneChannelReq,
    ChangeSceneChannelRsp,
    ServerSceneSyncDataNotice,
    StatusCode,
    SceneActionType,
)

import server.scene_data as scene_data
from utils.pb_create import make_SceneDataNotice, make_Achieve


@packet_handler(MsgId.ChangeSceneChannelReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = ChangeSceneChannelReq()
        req.ParseFromString(data)

        from private_channels import change, selected
        route, status = selected(session, req)
        if status!=StatusCode.StatusCode_OK:
            session.send(MsgId.ChangeSceneChannelRsp,ChangeSceneChannelRsp(status=status),packet_id)
            return
        scene, channel = route
        from private_bottle_intro import SCENE, PLAZA, enter_plaza
        moving = (session.scene_id, session.channel_id) != route
        if moving:
            notice = ServerSceneSyncDataNotice(status=StatusCode.StatusCode_OK)
            notice.data.add(player_id=session.player_id).server_data.add(action_type=SceneActionType.SceneActionType_LEAVE)
            scene_data.up_scene_action(session.scene_id, session.channel_id, notice)
            session.active_flag = None
            from private_field_activities import depart
            depart(session)
        previous_scene = session.scene_id
        change(session, scene, channel)

        rsp = ChangeSceneChannelRsp()
        rsp.status = StatusCode.StatusCode_OK

        rsp.scene_id = scene
        rsp.channel_id = session.channel_id
        rsp.channel_label = session.channel_id
        # rsp.password_allow_time = 0
        from realm_uids import local_uid
        rsp.target_player_id = local_uid(req.target_player_label) if req.target_player_label else 0

        session.send(MsgId.ChangeSceneChannelRsp, rsp, packet_id)

        # 更新场景
        session.send(MsgId.SceneDataNotice, make_SceneDataNotice(session), 0)
        if previous_scene == SCENE and scene == PLAZA:
            enter_plaza(session, sync_unlocks=True)

        from private_story_entry import scene_entered
        scene_entered(session, scene)

        from private_chat import nearby_history
        nearby_history(session)

        if scene == PLAZA:
            from private_inventory import store
            store(session)

        if moving:
            notice = ServerSceneSyncDataNotice(status=StatusCode.StatusCode_OK)
            sd = notice.data.add(player_id=session.player_id).server_data.add(action_type=SceneActionType.SceneActionType_ENTER)
            sd.player.CopyFrom(session.scene_player)
            scene_data.up_scene_action(session.scene_id, session.channel_id, notice)

        if previous_scene != session.scene_id:
            make_Achieve(session, session.scene_id)
            from private_story_objectives import explored
            explored(session, session.scene_id)
