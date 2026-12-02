from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId
from proto.net_pb2 import PlayerPingReq, PlayerPingRsp, PlayerUnlockFunctionNotice, StatusCode
import private_arcade_wallet
import private_abyss
import private_bless_tasks
import private_consumables
import private_events
import private_field_gathering
import private_fireworks
import private_life_skills
import private_mail
from private_entitlements import FURNITURE_UNLOCK
from private_request import set_after_commit
import time


@packet_handler(MsgId.PlayerPingReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        req = PlayerPingReq()
        req.ParseFromString(data)

        rsp = PlayerPingRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.client_time_ms = req.client_time_ms
        rsp.server_time_ms = int(time.time() * 1000)

        session.send(MsgId.PlayerPingRsp, rsp, packet_id)
        calendar = hasattr(session, "event_calendar")
        raw, mail_bounds = private_events.UNREAD_SETTINGS, None
        if getattr(session, "logged_in", False):
            if calendar:
                raw, mail_bounds = private_mail.heartbeat_settings(session)
            if getattr(session, "furniture_unlock_pending", False):
                session.send(MsgId.PlayerUnlockFunctionNotice, PlayerUnlockFunctionNotice(
                    status=StatusCode.StatusCode_OK, unlock_functions=[FURNITURE_UNLOCK]), 0)
                set_after_commit(session, "furniture_unlock_pending", False)
            private_abyss.refresh_title(session)
            private_fireworks.update(session, raw=raw)
            private_mail.poll(session, bounds=mail_bounds)
            private_bless_tasks.tick(session)
            private_consumables.tick(session)
            private_field_gathering.tick(session)
            if getattr(session,"fishing_cast",None):
                from private_fishing import tick as settle_cast
                settle_cast(session)
            private_arcade_wallet.recover(session)
            if getattr(session,"mp_room_team",0):
                from private_mp_rooms import tick
                tick(session)
            private_life_skills.refresh(session)
        if calendar:
            private_events.refresh(session, raw=raw)
