"""Exercise native part-time tasks, weekly counters and reward idempotence."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_first_quest import saved
from private_shop import CN, balance
from test_game_realm import join, login, next_msg
from test_native_gacha import call
from test_native_ground_loot import kill, travel
from utils import db


TASKS = (500103, 500108, 500110, 500101, 500114)
GOALS = (30, 3, 3, 5, 1)
OK = pb.StatusCode_OK


def run(root, resources):
    clock = [datetime(2026, 11, 29, 12, tzinfo=CN)]  # Sunday in the game's time zone.
    identity = LocalIdentity(root / "identity.sqlite3")
    roles = [identity.create_profile(name) for name in ("兼职甲", "兼职乙")]
    host = LocalGameService(identity, root, resources, port=0)

    def connect(index):
        client, _, pid = login(host.port, identity.issue_ticket(*roles[index]))
        main, _ = join(client)
        return client, pid, main.quest_detail

    def tasks(detail):
        rows = [quest for quest in detail.quests if quest.quest_id in TASKS]
        assert tuple(q.quest_id for q in rows) == TASKS, [q.quest_id for q in rows]
        assert all(len(q.conditions) == 1 for q in rows)
        return rows

    def remaining(detail):
        week = detail.daily_quest_bonus_week_left
        return week.bonus1_left, week.bonus2_left, week.bonus3_left

    def claim(client, packet, quest_id, kind=pb.EQuestType_DailyQuest):
        return call(client, "ClaimQuestReward", packet, quest_id=quest_id, quest_type=kind)

    def credits(pid):
        row = balance(pid, 109)
        return row.main_item.base_item.num if row else 0

    def progress_stamina():
        from private_part_time import record
        with host.lock, db.conn:
            session = host.active[roles[0][0]]
            record(session, 80, GOALS[0])
            session.publish()

    def rollover(client, packet):
        assert call(client, "PlayerPing", packet).status == OK
        for _ in range(12):
            notice = next_msg(client, MsgId.QuestNotice, pb.QuestNotice)
            if tuple(quest.quest_id for quest in notice.quests) == TASKS:
                assert all(q.status == pb.QuestStatus_InProgress and not q.conditions[0].progress
                           for q in notice.quests)
                return notice
        raise AssertionError("Missing part-time rollover QuestNotice")

    def battle(client, packet, state):
        response = call(client, "FlagBattleStateUpdate", packet, battle_id=110020,
                        mission_type=pb.EMissionType_NormalBattle, battle_state=state)
        assert response.status == OK, response

    with patch("private_shop.now", side_effect=lambda: clock[0]):
        host.start()
        try:
            client, pid, detail = connect(0)
            with client:
                rows = tasks(detail)
                assert [q.conditions[0].progress for q in rows] == [0] * 5
                assert [q.bonus_times for q in rows] == [20, 10, 10, 5, 5]
                assert tuple(q.conditions[0].condition_id for q in rows) == (
                    15001031, 15001081, 15001101, 15001011, 15001141)
                assert (detail.daily_quest_bonus_day_left.bonus1_left,
                        detail.daily_quest_bonus_day_left.bonus2_left,
                        detail.daily_quest_bonus_day_left.bonus3_left) == (1, 2, 2)
                assert remaining(detail) == (3, 5, 10)
                assert claim(client, 40, TASKS[3]).status == pb.StatusCode_Quest_Not_Finish
                assert claim(client, 41, 500102).status != OK
                travel(client, 42)
                assert kill(client, 43, 1006).status != OK
                for n in range(GOALS[3]):
                    packet = 50 + 4 * n
                    battle(client, packet, pb.Start)
                    assert kill(client, packet + 1, 1006).status == OK
                    assert kill(client, packet + 2, 1006).status == OK
                    with host.lock:
                        assert saved(pid, TASKS[3]).conditions[0].progress == n + 1
                    battle(client, packet + 3, pb.Finish)
                assert claim(client, 73, TASKS[3], pb.EQuestType_MainQuest).status != OK
                before = credits(pid)
                payout = claim(client, 74, TASKS[3])
                assert payout.status == OK and payout.quest.complete_count == 1
                assert payout.quest.status == pb.QuestStatus_Finish
                assert [(row.main_item.item_id, row.main_item.base_item.num)
                        for row in payout.items] == [(109, 500)]
                assert claim(client, 75, TASKS[3]).status == pb.StatusCode_REPEAT_GET_REWARD
                assert credits(pid) == before + 500

                # Supply a verified progress event through the common hook to test quota tier 1.
                progress_stamina()
                payout = claim(client, 76, TASKS[0])
                assert payout.status == OK
                assert [(row.main_item.item_id, row.main_item.base_item.num)
                        for row in payout.items] == [(109, 3000)]

            other, other_pid, other_detail = connect(1)
            with other:
                assert other_pid != pid and remaining(other_detail) == (3, 5, 10)
                assert [q.conditions[0].progress for q in tasks(other_detail)] == [0] * 5

            host.stop()
            host.start()
            client, same, detail = connect(0)
            with client:
                assert same == pid and remaining(detail) == (2, 5, 9)
                assert tasks(detail)[0].status == tasks(detail)[3].status == pb.QuestStatus_Finish
                assert claim(client, 77, TASKS[0]).status == pb.StatusCode_REPEAT_GET_REWARD
                assert credits(pid) == before + 3500

            # Monday before 05:00 is still the previous game day/week.
            clock[0] = datetime(2026, 11, 30, 4, 59, 59, tzinfo=CN)
            client, _, detail = connect(0)
            with client:
                assert remaining(detail) == (2, 5, 9)
                assert tasks(detail)[3].status == pb.QuestStatus_Finish
            clock[0] = datetime(2026, 11, 30, 5, tzinfo=CN)
            client, _, detail = connect(0)
            with client:
                assert remaining(detail) == (3, 5, 10)
                assert [q.conditions[0].progress for q in tasks(detail)] == [0] * 5
                assert claim(client, 78, TASKS[3]).status == pb.StatusCode_Quest_Not_Finish
                assert credits(pid) == before + 3500

                assert call(client, "PlayerPing", 79).status == OK
                for day, expected_multiplier in enumerate((20, 20, 20, 10)):
                    packet = 80 + 4 * day
                    if day:
                        clock[0] += timedelta(days=1, seconds=-1)
                        assert call(client, "PlayerPing", packet).status == OK
                        assert claim(client, packet + 1, TASKS[0]).status == pb.StatusCode_REPEAT_GET_REWARD
                        clock[0] += timedelta(seconds=1)
                        refresh = rollover(client, packet + 2)
                        assert refresh.quests[0].bonus_times == expected_multiplier
                        assert refresh.daily_quest_day_bonus_info.bonus1_left == int(expected_multiplier == 20)
                    progress_stamina()
                    payout = claim(client, packet + 3, TASKS[0])
                    assert payout.status == OK
                    assert [(row.main_item.item_id, row.main_item.base_item.num)
                            for row in payout.items] == [(109, 150 * expected_multiplier)]
            client, _, detail = connect(0)
            with client:
                assert remaining(detail) == (0, 4, 10)
                assert credits(pid) == before + 14000
        finally:
            host.stop()

    print("PASS part-time cards, verified kills and deduplication, protected rewards, account isolation, restart, daily heartbeat and weekly quota exhaustion")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as state:
        run(Path(state), parser.parse_args().resources)
