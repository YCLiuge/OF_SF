from network.packet_handler import PacketHandler, packet_handler
from network.msg_id import MsgId
import logging

from proto.net_pb2 import (
    PlayerMainDataRsp,
    Character,
    StatusCode,
    SceneDataNotice,
    ChatMsgRecordInitNotice,
    ChangeChatChannelRsp,
    QuestStatus,
    EQuestType_DailyQuest,
    RandomQuestBonus,
    PlayerQuestionnaireInfo,
    ServerSceneSyncDataNotice,
    SceneActionType,
    PetWarehouseLimitNotice,
)
import utils.db as db
from utils.res_loader import res
from private_warehouse import inventory_notices, send_snapshot
from utils.pb_create import make_SceneDataNotice, make_ScenePlayer
# Local-host branch: no cross-server forwarding.
import server.notice_sync as notice_sync
from server.scene_data import up_scene_action

logger = logging.getLogger(__name__)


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
        if unlocks != infos[1]:
            db.set_players_info(player_id, "unlock_functions", unlocks)
        from private_entitlements import FURNITURE_UNLOCK
        from private_request import set_after_commit
        # Applying the decoration unlock inside 1.1.12's initial PlayerModel
        # construction aborts login. Apply it through the normal unlock notice
        # after that model and the HUD have initialized.
        from private_bottle_intro import TUTORIAL_FUNCTIONS, enter_plaza, in_tutorial, panel_items

        tutorial = in_tutorial(session)
        rsp.unlock_functions.extend(key for key in unlocks if key != FURNITURE_UNLOCK
                                    and (not tutorial or key in TUTORIAL_FUNCTIONS))
        set_after_commit(session, "furniture_unlock_pending", not tutorial and FURNITURE_UNLOCK in unlocks)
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
        from private_consumables import login as load_consumables
        load_consumables(session, rsp)
        characters = [Character.FromString(blob) for blob in db.get_characters(player_id)]
        import_skills(player_id, characters)
        from private_character_appearance import repair_badges
        repair_badges(player_id,characters)
        upgrade_tools(player_id, characters)
        from private_achievement_lists import fill_character_receipts
        fill_character_receipts(player_id, characters)
        make_ScenePlayer(session)
        # Cross-server publication is disabled.

        if not session.restored_roster:
            from hidden_characters import REQUIRES_RESOURCES, compatible_team
            characters = [r for r in characters if r.character_id not in REQUIRES_RESOURCES]
            rsp.team.char1, rsp.team.char2, rsp.team.char3 = compatible_team(
                (rsp.team.char1, rsp.team.char2, rsp.team.char3))
        rsp.characters.extend(characters)

        rsp.scene_id = session.scene_id
        rsp.channel_id = session.channel_id

        for chapter in db.get_chapter(session.player_id):
            rsp.quest_detail.chapters.add().ParseFromString(chapter)
        rsp.quest_detail.random_quest_bonus_left.CopyFrom(RandomQuestBonus())
        from private_story_objectives import learned, explored
        learned(session,notify=False)
        explored(session,notify=False)
        from private_story_progress import restore as restore_story_progress
        from private_field_story import restore_missing_unlocks
        restore_story_progress(session)
        restore_missing_unlocks(session)
        from private_bless_tasks import ensure as prayer_tasks,catalog as prayer_catalog
        daily=prayer_tasks(session,repair_on_login=not session.logged_in)
        prayer_definitions=prayer_catalog()
        rsp.daily_task.tasks.update(dict(enumerate(daily,1)))
        quest_definitions = res.index("Quest", "quest")
        for quest in db.get_quest(session.player_id):
            tmp = rsp.quest_detail.quests.add()
            tmp.ParseFromString(quest)
            if (quest_definitions.get(tmp.quest_id, {}).get("new_type") == EQuestType_DailyQuest
                    or tmp.quest_id in prayer_definitions and tmp.quest_id not in daily):
                del rsp.quest_detail.quests[-1]
                continue
            if tmp.status == QuestStatus.QuestStatus_InProgress:
                session.quests[tmp.quest_id] = tmp
        from private_panel_quests import show_unpaid_commissions
        show_unpaid_commissions(player_id, rsp.quest_detail.quests)
        from private_part_time import snapshot as part_time_snapshot
        part_time_snapshot(session, rsp.quest_detail)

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
        from private_channels import occupied, recover_missing_furniture, return_hand
        recover_missing_furniture(player_id)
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
        # Pack initialization/reset precedes replaying warehouse balances and furniture.
        # This also leaves the final inventory packets safe to replay after reconnection.
        from private_inventory import restore_pack
        restore_pack(session)
        hidden_items = panel_items() if tutorial else ()
        send_snapshot(session, inventory_notices(player_id, occupied=reserved, hidden_items=hidden_items), initial=True)
        set_after_commit(session, "warehouse_sync_phase", "awaiting_collection")

        from private_activity_rewards import login as activity_sign_in
        activity_sign_in(session)

        session.send(MsgId.BlessTreeNotice, tree_progress, 0)

        from private_abyss import refresh_title
        refresh_title(session, login=True)
        rsp = SceneDataNotice()
        rsp.CopyFrom(make_SceneDataNotice(session, use_saved_pose=not session.start_at_plaza))
        session.send(MsgId.SceneDataNotice, rsp, 0)
        if session.start_at_plaza:
            enter_plaza(session)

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
