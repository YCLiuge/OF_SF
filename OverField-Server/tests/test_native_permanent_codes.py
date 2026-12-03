"""Redeem both permanent codes through the stock game protocol and verify durable personal effects."""
import argparse
from pathlib import Path
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode
from local_identity import LocalIdentity
from private_arcade_wallet import wallet
from private_gameplay_transaction import Rejected
from private_story_catalog import catalog
from private_wishes import send_mail
from test_game_realm import join_after_intro, login, temporary_realm
from test_native_events import rpc
from test_native_gacha import call
from utils import db


ITEMS, SAVE = "OFALLITEMS", "OFFULLSAVE"
STORIES = (1000001, 1000002, 1000601, 1000701)
NOTICES = {getattr(MsgId, name):getattr(pb, name) for name in
           ("PackNotice", "ReceiveMailNotice", "QuestNotice", "AchieveNotice")}


def redeem(sock, code, packet):
    return rpc(sock, "UseRedemptionCode", packet, notices=NOTICES, code=code)


def receipts(player):
    return {key for key, in db.conn.execute(
        "SELECT key FROM claimed_rewards WHERE player_id=? AND system='reward_code' AND key IN (?,?)",
        (player, ITEMS, SAVE))}


def mailbox(sock):
    response = call(sock, "GetMails", 80)
    assert response.status == pb.StatusCode_OK
    return {m.mail_id:m for m in response.mails}


def snapshot(player):
    # Compare the actual rows, including serialized fields and any pre-existing receipt dates.
    tables = ("items", "items_s", "quests", "chapters", "characters", "achieve", "collections",
              "claimed_rewards", "mail")
    return {table:db.conn.execute(f"SELECT * FROM {table} WHERE player_id=? ORDER BY 2", (player,)).fetchall()
            for table in tables}


def check_rollback(game, sock, player, code):
    before_mail = mailbox(sock)
    with game.lock:
        before = snapshot(player)
    attempted = []

    def fail_after_receipt_mail(*args, **kwargs):
        identifier = send_mail(*args, **kwargs)
        if not args[3]:
            attempted.append(identifier)
            raise Rejected(pb.StatusCode_Item_Get_Fail)
        return identifier

    # Fault on the last durable write, after inventory or the entire quest/world journal was staged.
    with patch("private_wishes.send_mail", side_effect=fail_after_receipt_mail):
        reply, frames = redeem(sock, code, 40)
    assert attempted and reply.status == pb.StatusCode_Item_Get_Fail and not frames
    assert mailbox(sock) == before_mail
    with game.lock:
        assert snapshot(player) == before and code not in receipts(player)


def check_claim(sock, player, code, packet):
    before_mail = mailbox(sock)
    before_balance = wallet(player, 101)
    success, frames = redeem(sock, code, packet)
    assert success.status == pb.StatusCode_OK and success.code == code
    delivered = [f.mail for f in frames if isinstance(f, pb.ReceiveMailNotice)]
    new_mail = {k:v for k, v in mailbox(sock).items() if k not in before_mail}
    assert {f.mail_id:f for f in delivered} == new_mail
    confirmations = [m for m in delivered if not m.items]
    assert len(confirmations) == 1 and not confirmations[0].overdue_day
    if code == ITEMS:
        packs = [f for f in frames if isinstance(f, pb.PackNotice)]
        assert len(packs) > 1 and all(len(f.items) <= 256 for f in packs)
        changes = [item.main_item for pack in packs for item in pack.items]
        assert any(i.item_id == 101 and i.base_item.num == before_balance+1 for i in changes)
        assert any(i.WhichOneof("item") == "weapon" and i.weapon.instance_id for i in changes)
        assert wallet(player, 101) == before_balance+1
    else:
        changed = {q.quest_id for f in frames if isinstance(f, pb.QuestNotice) for q in f.quests}
        main_steps = {key for _, _, steps in catalog().values() for key in steps}
        assert changed and changed.isdisjoint(main_steps), "main steps arrived without their chapter receipts"
        assert any(isinstance(f, pb.AchieveNotice) for f in frames)
        assert "卡顿" in confirmations[0].content
    assert redeem(sock, code, packet) == (success, [])
    assert redeem(sock, code, packet+1)[0].status == pb.StatusCode_REDEMPTION_CODE_USED
    assert mailbox(sock).keys() == before_mail.keys() | new_mail.keys()
    return new_mail


def check_world(sock):
    # This particular commission is handed in at the plaza NPC's position.
    record = pb.PlayerSceneRecordReq()
    point = record.data.char_recorder_data_lst.add(char_id=101001).pos
    point.x, point.y, point.z = -2538, 278, -2614
    sock.sendall(encode(MsgId.PlayerSceneRecordReq, record.SerializeToString(), 70))
    for kind, key in ((pb.EQuestType_DelegateQuest, 401001), (pb.EQuestType_ExtraQuest, 220012)):
        result = call(sock, "ClaimQuestReward", 71, quest_type=kind, quest_id=key)
        assert result.status == pb.StatusCode_REPEAT_GET_REWARD and not result.items, (kind, key, result)
    assert 11001001 in call(sock, "GetCollectMoonInfo", 72, scene_id=1).collected_moon_ids
    group = call(sock, "GetAchieveOneGroup", 73, group_id=60010000)
    assert group.is_reward and 60010021 in group.current_group_achieve_info.rewarded_achieve_id_lst
    medals = call(sock, "GetCharacterAchievementList", 74, character_id=101001)
    assert medals.rewarded_id_lst and set(medals.rewarded_id_lst) == {r.achieve_id for r in medals.character_achievement_lst}


def check_story_rewards(game, sock, player, *, stale_view):
    with game.lock:
        before = snapshot(player)
    for offset, story in enumerate(STORIES):
        _, _, steps = catalog()[story]
        for packet in (91 + offset * 2, 92 + offset * 2):
            result = call(sock, "ClaimQuestReward", packet, quest_type=pb.EQuestType_MainQuest, quest_id=story)
            assert not result.items, (story, result)
            if stale_view:
                assert result.status == pb.StatusCode_OK and result.quest.quest_id == steps[-1], result
                assert result.quest.status == pb.QuestStatus_Finish
            else:
                assert result.status == pb.StatusCode_REPEAT_GET_REWARD, result
    with game.lock:
        assert snapshot(player) == before, "a repeated story claim changed durable state"


def check_story_snapshot(main):
    rewarded = {c.chapter_id: set(c.rewarded_story_ids) for c in main.quest_detail.chapters}
    finished = {q.quest_id for q in main.quest_detail.quests if q.status == pb.QuestStatus_Finish}
    for story, (chapter, _, steps) in catalog().items():
        assert story in rewarded[chapter["i_d"]] and set(steps) <= finished, story


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    users = [identity.create_profile(name) for name in ("永久兑换甲", "永久兑换乙")]
    game = LocalGameService(identity, state, resources, port=0)

    def connect(user):
        sock, _, player = login(game.port, identity.issue_ticket(*user))
        sock.settimeout(12)
        main, _ = join_after_intro(sock)
        return sock, player, main

    game.start()
    try:
        a, first, _ = connect(users[0])
        b, second, _ = connect(users[1])
        with a, b:
            assert call(a, "InheritCodeUse", 25, code=SAVE).status == pb.StatusCode_REDEMPTION_CODE_NOT_EXIST
            check_rollback(game, a, first, ITEMS)
            first_items = check_claim(a, first, ITEMS, 40)
            assert receipts(first) == {ITEMS} and not receipts(second)
            check_rollback(game, a, first, SAVE)
            first_save = check_claim(a, first, SAVE, 45)
            check_world(a)
            check_story_rewards(game, a, first, stale_view=True)
            assert call(b, "ClaimQuestReward", 96, quest_type=pb.EQuestType_MainQuest,
                        quest_id=1000601).status == pb.StatusCode_BAD_REQ
            assert 11001001 not in call(b, "GetCollectMoonInfo", 72, scene_id=1).collected_moon_ids
            check_claim(b, second, SAVE, 50)
            assert receipts(second) == {SAVE}
            check_claim(b, second, ITEMS, 55)
        with game.slot_available:
            assert game.slot_available.wait_for(lambda: not game.active, timeout=5)
        game.stop()
        game.start()
        a, player, main = connect(users[0])
        with a:
            check_story_snapshot(main)
            assert player == first and receipts(first) == receipts(second) == {ITEMS, SAVE}
            remaining = mailbox(a)
            assert all(remaining.get(k) == m for k, m in (first_items | first_save).items())
            for number, code in enumerate((ITEMS, SAVE), 61):
                assert redeem(a, code, number)[0].status == pb.StatusCode_REDEMPTION_CODE_USED
            check_world(a)
            check_story_rewards(game, a, first, stale_view=False)
        with game.slot_available:
            assert game.slot_available.wait_for(lambda: not game.active, timeout=5)
    finally:
        game.stop()
    print("PASS both stock redemption requests, delivery and receipts, full rollback, player isolation, chapter reward refresh and restart.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with temporary_realm() as state:
        run(state, parser.parse_args().resources)
