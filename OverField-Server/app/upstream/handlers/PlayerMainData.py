from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId
import logging

from proto.net_pb2 import (
    PlayerMainDataRsp,
    Character,
    StatusCode,
    PackNotice,
    SceneDataNotice,
    ChatMsgRecordInitNotice,
    ChangeChatChannelRsp,
    QuestStatus,
    RandomQuestBonus,
    PlayerBuff,
    PlayerQuestionnaireInfo,
    ServerSceneSyncDataNotice,
    SceneActionType,
    PetWarehouseLimitNotice,
)
import utils.db as db
from utils.res_loader import res
from utils.pb_create import make_SceneDataNotice, make_ScenePlayer
# Local-host branch: no cross-server forwarding.
import server.notice_sync as notice_sync
from server.scene_data import up_scene_action

logger = logging.getLogger(__name__)


def inventory_notices(player_id, unlocks=(), occupied=None):
    """Build the login packets in stored order, with one packet per first-seen bag tag."""
    rows = db.db.execute(
        "SELECT item_detail_blob FROM items WHERE player_id=? "
        "UNION ALL SELECT item_detail_blob FROM items_s WHERE player_id=?",
        (player_id, player_id),
    )
    notices = {}
    treasures = []
    last_tag = None
    packet = PackNotice(status=StatusCode.StatusCode_OK)
    for blob, in rows:
        # Most consecutive stored items have the same tag. Decode directly into their packet.
        detail = packet.items.add()
        detail.ParseFromString(blob)
        tag = detail.main_item.item_tag
        if tag != last_tag:
            if last_tag is not None:
                target = notices.get(tag)
                if target is None:
                    target = PackNotice(status=StatusCode.StatusCode_OK)
                target.items.append(detail)
                del packet.items[-1]
                packet = target
                detail = packet.items[-1]
            notices[tag] = packet
            last_tag = tag
        if detail.main_item.HasField("treasure"):
            treasures.append(detail)

    # Legacy repairs write items_s. Exhaust the read cursor before changing that table.
    if treasures:
        from private_treasure_dig import repair
        for detail in treasures:
            repair(player_id, detail)
    if 100000008 in unlocks:
        # MoonStoneModel reads this item from the bag when opening the current map's tree.
        # The realm also advertises the ability before its tutorial awards the physical marker.
        from private_badge_tree import project_tree_marker
        project_tree_marker(player_id, notices)
    if occupied:
        from proto import net_pb2 as pb
        from utils.pb_create import make_item
        packet = notices.setdefault(pb.EBagItemTag_Furniture, PackNotice(status=StatusCode.StatusCode_OK))
        missing = dict(occupied)
        for detail in packet.items:
            info = detail.main_item
            info.base_item.num += missing.pop(info.item_id, 0)
        for template, count in missing.items():
            packet.items.add().CopyFrom(make_item(template, count, player_id))
    return notices.values()


@packet_handler(MsgId.PlayerMainDataReq)
class Handler(PacketHandler):
    def handle(self, session, data: bytes, packet_id: int):
        player_id = session.player_id

        rsp = PlayerMainDataRsp()
        rsp.status = StatusCode.StatusCode_OK
        rsp.player_id = session.player_id

        infos = db.get_players_info(
            player_id,
            "player_name,unlock_functions,level,exp,head,sign,sex,avatar_frame,pendant,world_level,phone_background,create_time,team,birthday,is_hide_birthday,account_type,pet_instance_id",
        )
        configured = [row["i_d"] for row in res["PlayerUnlock"]["player_unlock"]["datas"]]
        unlocks = list(dict.fromkeys([*(infos[1] or ()), *configured]))
        from private_badge_tree import TREE_UNLOCK, earned_tree_access, fund_seals
        if not session.logged_in:
            fund_seals(player_id)
        if TREE_UNLOCK in unlocks and not earned_tree_access(player_id):
            unlocks.remove(TREE_UNLOCK)
        if unlocks != infos[1]:
            db.set_players_info(player_id, "unlock_functions", unlocks)
        from private_entitlements import FURNITURE_UNLOCK
        from private_request import set_after_commit
        # Applying the decoration unlock inside 1.1.12's initial PlayerModel
        # construction aborts login. Apply it through the normal unlock notice
        # after that model and the HUD have initialized.
        rsp.unlock_functions.extend(key for key in unlocks if key != FURNITURE_UNLOCK)
        set_after_commit(session, "furniture_unlock_pending", FURNITURE_UNLOCK in unlocks)
        (
            rsp.player_name,
            _,
            rsp.level,
            rsp.exp,
            session.avatar_id,
            rsp.sign,
            rsp.sex,
            rsp.appearance.avatar_frame,
            rsp.appearance.pendant,
            rsp.world_level,
            rsp.phone_background,
            rsp.create_time,
            [rsp.team.char1, rsp.team.char2, rsp.team.char3],
            rsp.birthday,
            rsp.is_hide_birthday,
            rsp.account_type,
            rsp.pet_instance_id,
        ) = infos
        from private_garden_residents import own_residents
        own_residents(player_id,rsp.placed_characters)
        rsp.hide_value, = db.get_players_info(player_id, "hide_value")
        rsp.head = session.avatar_id
        session.player_name = rsp.player_name
        logger.info(f"Player login: {session.player_name}({session.player_id})")
        from private_character_training import import_skills
        from private_field_gathering import upgrade_tools
        import_skills(player_id)
        characters = [Character.FromString(blob) for blob in db.get_characters(player_id)]
        upgrade_tools(player_id, characters)
        make_ScenePlayer(session)
        # Cross-server publication is disabled.

        rsp.characters.extend(characters)

        rsp.scene_id = session.scene_id
        rsp.channel_id = session.channel_id

        for chapter in db.get_chapter(session.player_id):
            rsp.quest_detail.chapters.add().ParseFromString(chapter)
        rsp.quest_detail.random_quest_bonus_left.CopyFrom(RandomQuestBonus())
        from private_story_objectives import learned, explored
        learned(session,notify=False)
        explored(session,notify=False)
        from private_bless_tasks import ensure as prayer_tasks,catalog as prayer_catalog
        daily=prayer_tasks(session,repair_on_login=not session.logged_in)
        prayer_definitions=prayer_catalog()
        rsp.daily_task.tasks.update(dict(enumerate(daily,1)))
        for quest in db.get_quest(session.player_id):
            tmp = rsp.quest_detail.quests.add()
            tmp.ParseFromString(quest)
            if tmp.quest_id in prayer_definitions and tmp.quest_id not in daily:
                del rsp.quest_detail.quests[-1]
                continue
            if tmp.status == QuestStatus.QuestStatus_InProgress:
                session.quests[tmp.quest_id] = tmp
        from private_panel_quests import show_unpaid_commissions
        show_unpaid_commissions(player_id, rsp.quest_detail.quests)

        rsp.player_buffs.add().system_type = PlayerBuff.BuffSystemType_GLOBAL
        from private_outfit_dye import fill_login
        fill_login(player_id, rsp)
        # Normal account values in the 1.1.12 national profile snapshot.
        rsp.player_drop_rate_info.kill_drop_rate = 100
        rsp.player_drop_rate_info.treasure_drop_rate = 100
        rsp.questionnaire_info.CopyFrom(PlayerQuestionnaireInfo())
        rsp.player_label = player_id
        rsp.channel_label = session.channel_id
        rsp.month_card_over_due_time = db.get_month_card_over_due_time(player_id)
        rsp.garden_likes_num, _, _, _, _ = db.get_garden_info(player_id)
        rsp.month_card_reward_days = db.get_month_card_reward_days(player_id)
        from private_arcade_wallet import snapshot, recover
        snapshot(session,rsp.daily_task)
        recover(session)
        from private_appearance import phone_case
        rsp.phone_case=phone_case(player_id)
        from private_secondary_password import snapshot as secondary_status
        secondary_status(session, rsp)
        from private_channels import occupied, return_hand
        return_hand(player_id)
        reserved = occupied(player_id)
        for template, count in reserved.items():
            rsp.furniture_item_info.add(item_id=template, num=count)
        session.send(MsgId.PlayerMainDataRsp, rsp, packet_id)  # 1005,1006

        from private_social_profile import daily, gift_count
        gift_count(session, daily(player_id)[1])

        from private_recovery import settle_vitality
        settle_vitality(player_id)

        from private_bless_tree import login_notice as bless_tree_notice
        tree_progress = bless_tree_notice(player_id)
        for packet in inventory_notices(player_id, unlocks, reserved):
            session.send(MsgId.PackNotice, packet, 0, inventory_snapshot=True)

        from private_inventory import slots, publish
        publish(session, slots(player_id).values(), clear=True)

        from private_activity_rewards import login as activity_sign_in
        activity_sign_in(session)

        session.send(MsgId.BlessTreeNotice, tree_progress, 0)

        from private_abyss import refresh_title
        refresh_title(session, login=True)
        rsp = SceneDataNotice()
        rsp.CopyFrom(make_SceneDataNotice(session))
        session.send(MsgId.SceneDataNotice, rsp, 0)

        from private_chat import login as init_chat
        init_chat(session,packet_id)
        from private_entitlements import notify as notify_collections
        notify_collections(session)

        rsp = PetWarehouseLimitNotice()
        rsp.status = StatusCode.StatusCode_OK
        from private_pets import capacity
        rsp.warehouse_limit = capacity(player_id)
        session.send(MsgId.PetWarehouseLimitNotice, rsp, packet_id)

        # 视为完成登录，同步场景玩家并广播加入事件
        if session.logged_in == False:
            session.logged_in = True
            from private_action_challenge import restore as restore_challenge
            restore_challenge(session)
            from private_mp_teams import on_login as mp_login
            mp_login(session)
            from private_welcome_mail import deliver_once
            deliver_once(session)
            from private_wishes import deliver
            deliver(session)
            from private_mail import deliver_published
            deliver_published(session)

            notice = ServerSceneSyncDataNotice()
            notice.status = StatusCode.StatusCode_OK
            d = notice.data.add()
            d.player_id = session.player_id
            sd = d.server_data.add()
            sd.action_type = SceneActionType.SceneActionType_ENTER
            sd.player.CopyFrom(session.scene_player)
            up_scene_action(session.scene_id, session.channel_id, notice)

            # 同步时间
            rsp = ServerSceneSyncDataNotice()
            rsp.status = StatusCode.StatusCode_OK
            tmp = rsp.data.add().server_data.add()
            tmp.action_type = SceneActionType.SceneActionType_TOD_UPDATE
            from private_fireworks import scene_seconds
            tmp.tod_time = scene_seconds(session,int(notice_sync.tod_time)) % 86400
            session.send(MsgId.ServerSceneSyncDataNotice, rsp, 0)
