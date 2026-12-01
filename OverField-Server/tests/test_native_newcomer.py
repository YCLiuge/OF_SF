"""Original seven-day newcomer tasks, real outfit/potion actions, tier claims and date gates."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from local_game_service import LocalGameService, pb
from local_identity import LocalIdentity
import private_newcomer as newcomer
from private_gacha import setup as setup_gacha
from private_shop import CN, balance
from realm_database import open_game_database
from realm_events import NEWCOMER, available, configure
from test_game_realm import login
from test_native_events import DAILY, GOAL, rpc, toggled
from utils import db, res_loader
from utils.pb_create import make_item


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    slots = [identity.create_profile(name) for name in ("新人甲", "新人乙")]
    game = LocalGameService(identity, root, resources, port=0)
    when = [datetime(2026, 11, 24, 10, tzinfo=CN)]
    entry = next(row for row in available() if row["id"] == NEWCOMER)
    assert len([r for r in entry["rewards"] if "goal" in r]) == 70
    assert [r["required"] for r in entry["rewards"] if "tier" in r] == list(range(15, 106, 15))

    def connect(i):
        sock, _, pid = login(game.port, identity.issue_ticket(*slots[i]))
        stock, first = rpc(sock, "PlayerMainData", 3)
        _, rest = rpc(sock, "PlayerPing", 4)
        return sock, pid, stock, first + rest

    def view(frames):
        return next(info for n in frames if isinstance(n, pb.ActivityQuestDataNotice)
                    for info in n.info if info.activity_id == NEWCOMER)

    def claim(sock, seq, param, tier=False):
        return rpc(sock, "ActivityQuestReward", seq, activity_id=NEWCOMER, param=param, is_progress=tier)

    def count(pid, key):
        return (balance(pid, key) or pb.ItemDetail()).main_item.base_item.num

    with patch("private_shop.now", side_effect=lambda: when[0]):
        game.start()
        try:
            first, pid, stock, initial = connect(0)
            second, peer, _, _ = connect(1)
            with first, second:
                with game.lock, db.conn:
                    for player in (pid, peer):
                        db.set_players_info(player, "create_time", int(when[0].timestamp()))
                assert NEWCOMER in toggled(initial, True)
                assert view(initial).activity_id == 1001
                assert claim(first, 8, 80100107)[0].status != pb.StatusCode_OK  # No world-challenge evidence.
                assert claim(first, 9, 80100110)[0].status != pb.StatusCode_OK
                assert claim(first, 10, 1, tier=True)[0].status == pb.StatusCode_ITEM_NOT_ENOUGH
                current = next(c for c in stock.characters if c.character_id == 101001)
                preset = pb.OutfitPreset()
                preset.CopyFrom(current.outfit_presets[1])
                preset.clothes = 4011023
                assert rpc(first, "OutfitPresetUpdate", 11, char_id=101001, preset=preset)[0].status == pb.StatusCode_OK
                assert claim(first, 12, 80100110)[0].status != pb.StatusCode_OK  # Saving an inactive preset is not wearing it.
                assert rpc(first, "OutfitPresetSwitch", 13, char_id=101001, use_preset_index=1)[0].status == pb.StatusCode_OK
                reward, notices = claim(first, 14, 80100110)
                assert reward.status == pb.StatusCode_OK and 80100110 in view(notices).reward_achieve
                assert {d.main_item.item_id: d.main_item.base_item.num for d in reward.rewards} == {270: 2, 6001: 3}
                assert claim(first, 14, 80100110)[0].status == pb.StatusCode_REPEAT_GET_REWARD
                assert claim(second, 15, 80100110)[0].status != pb.StatusCode_OK
                # A fixture supplies exactly the remaining tier tokens, independently of the tested task reward.
                with game.lock, db.conn:
                    token = make_item(6001, 15, pid)
                    db.set_item_detail(pid, token.SerializeToString(), 6001)
                    limit = count(pid, 110)
                tier, notices = claim(first, 16, 1, tier=True)
                assert tier.status == pb.StatusCode_OK and tier.is_progress
                assert tier.reward_id == view(notices).progress_reward == 2 and tier.param == 1
                with game.lock:
                    assert count(pid, 110) == limit+1 and count(pid, 6001) == 15
                assert claim(first, 17, 1, tier=True)[0].status == pb.StatusCode_REPEAT_GET_REWARD
                assert claim(second, 18, 1, tier=True)[0].status == pb.StatusCode_ITEM_NOT_ENOUGH
                assert rpc(first, "ActivityRegularReward", 19, activity_id=DAILY, param=GOAL, pool_type=1)[0].status == pb.StatusCode_OK
                assert rpc(first, "ItemUse", 20, item_id=180, num=1)[0].status == pb.StatusCode_OK
                assert claim(first, 21, 80100308)[0].status != pb.StatusCode_OK  # Active goal, day 3 still locked.
                with game.lock, db.conn:
                    for key, total in ((80100203, 30), (80100209, 1), (80100210, 1)):
                        db.set_achieve(pid, key, pb.Achieve(achieve_id=key, count=total).SerializeToString())
                assert claim(first, 30, 2)[0].status == pb.StatusCode_FAIL
                when[0] += timedelta(days=1)
                assert claim(second, 31, 2)[0].status == pb.StatusCode_FAIL
                with game.lock, db.conn:
                    db.set_item_detail(pid, make_item(6001, 0xffffffff, pid).SerializeToString(), 6001)
                    before = count(pid, 1101)
                failed, frames = claim(first, 32, 2)
                assert failed.status == pb.StatusCode_Item_Get_Fail and not failed.rewards
                assert not any(isinstance(n, pb.PackNotice) for n in frames)
                with game.lock, db.conn:
                    assert count(pid, 1101) == before
                    db.set_item_detail(pid, make_item(6001, 15, pid).SerializeToString(), 6001)
                # The stock UI sends the day number, and updates all completed rows on that day.
                group, notices = claim(first, 33, 2)
                day_two = {80100203, 80100209, 80100210}
                assert group.status == pb.StatusCode_OK and group.param == 2 and not group.is_progress
                assert set(view(notices).reward_achieve) == day_two | {80100110}
                assert {d.main_item.item_id: d.main_item.base_item.num for d in group.rewards} == {1101: 1, 190: 25, 1030: 2, 6001: 7}
                assert claim(first, 34, 2)[0].status == pb.StatusCode_REPEAT_GET_REWARD
                assert claim(first, 35, 80100209)[0].status == pb.StatusCode_REPEAT_GET_REWARD
                assert claim(first, 36, 80100206)[0].status == pb.StatusCode_FAIL
                when[0] += timedelta(days=1)
                day_three, notices = claim(first, 22, 80100308)
                assert day_three.status == pb.StatusCode_OK and view(notices).open_day == 3
                configure(root, {"events": [{"id": NEWCOMER, "enabled": False, "opens_at": None, "closes_at": None}]})
                assert claim(first, 23, 80100308)[0].status == pb.StatusCode_Activity_Close
                configure(root, {"events": []})
        finally:
            game.stop()
        game.start()
        try:
            first, _, _, state = connect(0)
            second, _, _, other = connect(1)
            with first, second:
                assert view(state).progress_reward == 2 and set(view(state).reward_achieve) == day_two | {80100110, 80100308}
                assert not view(other).progress_reward and not view(other).reward_achieve
                assert view(state).open_day == 3 and view(other).open_day == 3
        finally:
            game.stop()
    print("PASS native newcomer 7 days, 70 tasks, 7 tiers, verified outfit and potion actions, age gates, unsupported goals uncredited, saved receipts and role isolation.")


def check_progress_sources(root, resources):
    res_loader.init(resources)
    open_game_database(LocalIdentity(root / "identity.sqlite3"), root)
    try:
        setup_gacha()
        messages = []
        pid = 1
        session = SimpleNamespace(player_id=pid, active_event_ids={newcomer.NEWCOMER},
                                  send=lambda kind, msg, packet: messages.append(msg))
        now = datetime(2026, 11, 28, 12, tzinfo=CN)

        def tick():
            session.newcomer_checked = float("-inf")
            messages.clear()
            newcomer.heartbeat(session, now)
            return session.newcomer_counts

        def saved(key):
            raw = db.get_achieve(pid, key)
            return pb.Achieve.FromString(raw).count if raw else 0

        with db.conn:
            db.conn.execute("INSERT INTO players(player_id,player_name) VALUES(1,'progress')")
            db.set_players_info(pid, "team", [])
        path = next(name for _, database, name in db.conn.execute("PRAGMA database_list") if database == "main")
        with closing(sqlite3.connect(path)) as writer:
            assert tick()[80100302] == 0
            assert tick() is session.newcomer_snapshot.counts and not messages
            stable = session.newcomer_snapshot
            with writer:
                writer.execute("INSERT INTO players(player_id,player_name) VALUES(2,'other')")
                writer.execute("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(2,1,1,0)")
            assert tick() is stable.counts and not messages
            for count in (2, 1):
                raw = pb.Achieve(achieve_id=80100302, count=count).SerializeToString()
                with writer:
                    writer.execute("INSERT OR REPLACE INTO achieve VALUES(?,?,?)", (pid, 80100302, raw))
                assert tick()[80100302] == count
                assert [(a.achieve_id, a.count) for m in messages for a in m.achieves] == [(80100302, count)]

            # All derived sources must remain observable even with unchanged achievement rows.
            actor = pb.Character(character_id=101001, level=30, star=3)
            quest = pb.Quest(quest_id=101097, status=pb.QuestStatus_Finish)
            with writer:
                writer.execute("INSERT INTO characters VALUES(?,?,?)", (pid, actor.character_id, actor.SerializeToString()))
                writer.execute("INSERT INTO quests VALUES(?,?,?)", (pid, quest.quest_id, quest.SerializeToString()))
                writer.execute("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(1,1,1,0)")
                writer.execute("INSERT INTO player_kv VALUES(1,'life_book',?,2)", (f"{pb.LIFE_TYPE_Handicraft}:17",))
            with db.conn:
                db.set_players_info(pid, "team", [101001, 101002])
            expected = {80100301: 1, 80100703: 1, 80100305: 1, 80100203: 1, 80100706: 2, 80100104: 2}
            db.conn.execute("BEGIN")
            first = tick()
            assert all(first[k] == v and saved(k) == v for k, v in expected.items())
            db.conn.rollback()
            assert all(saved(k) == 0 for k in expected)
            with db.conn:
                retry = tick()
                assert all(retry[k] == v and saved(k) == v for k, v in expected.items())
            assert tick() is session.newcomer_snapshot.counts and not messages

            # A large imported character with an unknown length-delimited protobuf field stays readable.
            large = actor.SerializeToString() + b"\xfa\x7f\x80\x80\x01" + bytes(16384)
            with writer:
                writer.execute("UPDATE characters SET character_blob=? WHERE player_id=?", (large, pid))
            assert tick() == retry and session.newcomer_snapshot is None
    finally:
        db.exit()
    print("PASS exact newcomer sources, external reductions, role and quest changes, rolled-back progress and large saves.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    resources = parser.parse_args().resources
    with TemporaryDirectory() as tmp:
        run(Path(tmp), resources)
    with TemporaryDirectory() as tmp:
        check_progress_sources(Path(tmp), resources)
