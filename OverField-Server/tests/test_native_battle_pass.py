"""Check the national pass and anniversary wish on two private players over TCP."""
import argparse
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
from private_battle_pass import WISH
from private_dungeons import _table
from private_shop import CN, balance
from test_game_realm import login
from test_observed_initialization import call
from utils import db


PASS, TEMPLATE, DAILY, DUNGEON, SEASON, LOGIN_60 = 260815070, 10190, 80200100, 80200101, 80200500, 80509201


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    slots = [identity.create_profile(label) for label in ("通行甲", "通行乙")]
    game = LocalGameService(identity, state, resources, port=0)
    clock = [datetime(2026, 11, 24, 3, 55, tzinfo=CN)]

    def connect(index, draws=0):
        sock, _, player = login(game.port, identity.issue_ticket(*slots[index]))
        sock.sendall(encode(MsgId.PlayerMainDataReq, pb.PlayerMainDataReq().SerializeToString(), 3))
        active, passes, wish = set(), None, None
        for _ in range(180):
            h, buf = receive(sock)
            if h.msg_id == MsgId.ActivityChangeNotice:
                change = pb.ActivityChangeNotice.FromString(buf)
                if change.is_open:
                    active.update(change.activity_id)
            if h.msg_id == MsgId.ActivityBattlePassInfoNotice:
                passes = pb.ActivityBattlePassInfoNotice.FromString(buf)
            if h.msg_id == MsgId.ActivityRegularDataNotice:
                wish = next((i for i in pb.ActivityRegularDataNotice.FromString(buf).info if i.activity_id == WISH), wish)
            if passes and wish and {PASS, WISH} <= active:
                counts = {goal.achieve_id: goal.count for goal in passes.quest_info_lst}
                assert [counts[SEASON + offset] for offset in range(3)] == [min(draws, cap) for cap in (10, 20, 30)]
                return sock, player, next(i for i in passes.info if i.activity_id == PASS), wish
        sock.close()
        raise AssertionError("Expected both native activity IDs and their progress notifications")

    def count(player, item):
        with game.lock:
            return balance(player, item).main_item.base_item.num

    def goal(sock, key, aid=PASS):
        return call(sock, "GetActivityBattlePassQuestReward", activity_battle_pass_id=aid, achieve_id=key)

    def tier(sock, level, free=True, aid=PASS):
        return call(sock, "GetActivityBattlePassLevelReward", activity_battle_pass_id=aid, level=level, is_get_free_reward=free)

    def wish_reward(sock):
        return call(sock, "ActivityRegularReward", activity_id=WISH, param=LOGIN_60, pool_type=3)

    with patch("private_shop.now", side_effect=lambda: clock[0]):
        game.start()
        try:
            a, pid, info, wish = connect(0)
            b, bid, other, _ = connect(1)
            with a, b:
                assert info.level == 0 and not info.has_buy and not other.total_exp and not wish.param1
                assert tier(a, 1).status == pb.StatusCode_BattlePass_LevelLimit
                assert tier(a, 1, False).status == pb.StatusCode_BattlePass_Not_Buy
                assert goal(a, DUNGEON).status != pb.StatusCode_OK
                assert goal(a, SEASON).status != pb.StatusCode_OK
                assert goal(a, DAILY, TEMPLATE).add_exp == 200
                assert goal(a, DAILY).status == pb.StatusCode_BattlePass_QuestRewarded
                assert goal(b, DAILY).current_total_exp == 200
                with game.lock, db.conn:
                    for _ in range(10):
                        db.conn.execute("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(?,?,?,?)",
                                        (pid, 1, 1, int(clock[0].timestamp())))
                assert goal(a, SEASON).status == pb.StatusCode_OK
                assert goal(b, SEASON).status != pb.StatusCode_OK
                with game.lock, db.conn:
                    db.conn.executemany("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(?,?,?,?)",
                                        ((bid, 1, 1, int(clock[0].timestamp())) for _ in range(20)))
                combined = goal(b, 0, TEMPLATE)
                assert combined.status == pb.StatusCode_OK and combined.add_exp > 0
                assert combined.current_total_exp == 200 + combined.add_exp
                assert goal(b, SEASON).status == pb.StatusCode_BattlePass_QuestRewarded
                assert goal(b, SEASON + 1).status == pb.StatusCode_BattlePass_QuestRewarded
                assert goal(b, 0).add_exp == 0
                stars = count(pid, 102)
                paid = call(a, "ActivityBattlePassBuyExp", activity_battle_pass_id=PASS)
                assert paid.status == pb.StatusCode_OK and paid.battle_pass_lv >= 1 and count(pid, 102) == stars-50
                item = _table("BattlePass", "battle_pass")[TEMPLATE]["battle_pass_level_ups"][0]["battle_pass_reward"][0]
                coin = count(pid, item["item_i_d"])
                assert tier(a, 1).status == pb.StatusCode_OK and count(pid,item["item_i_d"]) == coin+item["item_num"]
                assert tier(a, 1, aid=TEMPLATE).status == pb.StatusCode_BattlePass_LvRewarded
                assert tier(a, 0).status == pb.StatusCode_OK
                assert count(pid, item["item_i_d"]) == coin + item["item_num"]
                assert wish_reward(a).status != pb.StatusCode_OK
                assert call(a, "ActivityUploadWishTxt", activity_id=WISH, txt=" ").status != pb.StatusCode_OK
                text = call(a, "ActivityUploadWishTxt", activity_id=WISH, txt="希望重逢")
                assert text.status == pb.StatusCode_OK and text.txt == "希望重逢"
                with game.lock, db.conn:
                    db.conn.execute("INSERT INTO player_kv VALUES(?,'private_pass',?,1)", (pid,str(TEMPLATE)))
                    db.conn.execute("UPDATE private_login_days SET days=59 WHERE player=? AND activity=?", (pid,WISH))
                    # Legacy imports can have out-of-order timestamps across pools. A draw
                    # exactly at opening counts, while previous-season and future draws do not.
                    opening = int(datetime(2026,11,1,tzinfo=CN).timestamp())
                    after_restart = int((clock[0] + timedelta(days=1)).timestamp())
                    db.conn.executemany("INSERT INTO gacha_record(player_id,gacha_id,item_id,gacha_time) VALUES(?,?,?,?)",
                                        ((pid, 2, 1, stamp) for stamp in [after_restart, opening-1] + [opening]*17))
                clock[0] += timedelta(minutes=5)
                assert goal(a, DAILY).status == pb.StatusCode_OK
                assert wish_reward(a).status == pb.StatusCode_OK and wish_reward(a).status == pb.StatusCode_REPEAT_GET_REWARD
                assert wish_reward(b).status != pb.StatusCode_OK
        finally:
            game.stop()
        game.start()
        try:
            a, _, info, wish = connect(0, draws=27)
            b, _, other, wish_b = connect(1, draws=20)
            with a,b:
                assert info.has_buy and list(info.free_lv_reward_lst) == list(range(1, paid.battle_pass_lv + 1))
                assert len(info.payment_lv_reward_lst) == 70 and tier(a,1,False).status == pb.StatusCode_BattlePass_LvRewarded
                assert set(info.season_achieve_reward_lst) == {SEASON} and list(info.daily_achieve_reward_lst) == [DAILY]
                assert wish.param1 and wish.pool_achieve[0].is_reward and not wish_b.param1 and not wish_b.pool_achieve[0].is_reward
                assert not other.has_buy and not other.free_lv_reward_lst and other.total_exp == combined.current_total_exp
                clock[0] = datetime(2027,1,1,0,0,tzinfo=CN)
                assert goal(a,DAILY).status == pb.StatusCode_Activity_Close
                assert tier(a,1).status == pb.StatusCode_Activity_Close
                from private_events import current, settings
                from realm_event_cycles import scope
                next_wish = current(_table("Activity", "activity")[WISH], clock[0], settings(clock[0]))
                next_key = scope(next_wish)
                assert next_key != WISH and wish_reward(a).status == pb.StatusCode_FAIL
                renewed = call(a, "ActivityUploadWishTxt", activity_id=WISH, txt="下一期愿望")
                assert renewed.status == pb.StatusCode_OK
                with game.lock, db.conn:
                    assert db.conn.execute("SELECT days FROM private_login_days WHERE player=? AND activity=?",
                                           (pid, next_key)).fetchone()[0] == 1
                    assert dict(db.conn.execute("SELECT k,v FROM player_kv WHERE player_id=? AND ns='wish_txt'", (pid,))) == {
                        str(WISH): "希望重逢", str(next_key): "下一期愿望",
                    }
                    db.conn.execute("UPDATE private_login_days SET days=59 WHERE player=? AND activity=?", (pid, next_key))
                clock[0] += timedelta(days=1)
                assert wish_reward(a).status == pb.StatusCode_OK and wish_reward(a).status == pb.StatusCode_REPEAT_GET_REWARD
                assert wish_reward(b).status == pb.StatusCode_FAIL
        finally:
            game.stop()
    print("PASS native pass and anniversary wish activation, progress, rewards, purchases, duplicate prevention, separate roles, restart and renewal.")


def check_rotation(state, resources):
    from private_battle_pass import rotation_key
    from private_events import current, settings
    from private_gifts import claim
    from private_offer_mail import settle
    from test_native_events import NOTICES, rpc, toggled
    from utils.pb_create import make_item

    first_id, first_shop = 10000, 100000
    stock_start = datetime(2025, 3, 1, 5, tzinfo=CN)
    cutoff = datetime(2026, 12, 1, tzinfo=CN)
    first_duration = datetime(2025, 5, 1, tzinfo=CN) - stock_start
    moment = [cutoff - timedelta(seconds=1)]
    sequence = count(101)
    observed = {**NOTICES, MsgId.ActivityBattlePassInfoNotice: pb.ActivityBattlePassInfoNotice}
    identity = LocalIdentity(state / "identity.sqlite3")
    roles = [identity.create_profile(name) for name in ("通行证复刻甲", "通行证复刻乙")]
    game = LocalGameService(identity, state, resources, port=0)

    def ask(sock, name, **parameters):
        return rpc(sock, name, next(sequence), notices=observed, **parameters)

    def watch(sock):
        return ask(sock, "PlayerPing")[1] + ask(sock, "PlayerPing")[1]

    def view(frames, ident):
        return next(info for frame in frames if isinstance(frame, pb.ActivityBattlePassInfoNotice)
                    for info in frame.info if info.activity_id == ident)

    def opening(ident):
        row = _table("Activity", "activity")[ident]
        return current(row, moment[0], settings(moment[0]))

    def buy_level(sock, ident):
        return ask(sock, "ActivityBattlePassBuyExp", activity_battle_pass_id=ident)[0]

    def first_tier(sock):
        return ask(sock, "GetActivityBattlePassLevelReward", activity_battle_pass_id=first_id,
                   level=1, is_get_free_reward=True)[0]

    def first_daily(sock):
        return ask(sock, "GetActivityBattlePassQuestReward", activity_battle_pass_id=first_id,
                   achieve_id=DAILY)[0]

    def shop_info(sock):
        return ask(sock, "ShopInfo", shop_id=first_shop)[0]

    with patch("private_shop.now", side_effect=lambda: moment[0]):
        game.start()
        try:
            from private_battle_pass import active_seasons
            seasons = sorted((row for row in _table("Activity", "activity").values()
                              if row.get("new_activity_type") == 3), key=lambda row: row["opening_time"])
            assert len(seasons) == 20
            for row in seasons:
                start = datetime.fromisoformat(row["opening_time"]).replace(tzinfo=CN)
                finish = datetime.fromisoformat(row["closing_time"]).replace(tzinfo=CN)
                assert [item["i_d"] for item in active_seasons(start)] == [row["i_d"]]
                reopened = active_seasons(start + (cutoff - stock_start))
                assert [item["i_d"] for item in reopened] == [row["i_d"]]
                assert datetime.fromisoformat(reopened[0]["closing_time"]).replace(tzinfo=CN) == finish + (cutoff - stock_start)
            a, _, player = login(game.port, identity.issue_ticket(*roles[0]))
            b, _, premium_player = login(game.port, identity.issue_ticket(*roles[1]))
            with a, b:
                assert ask(a, "PlayerMainData")[0].status == pb.StatusCode_OK
                assert ask(b, "PlayerMainData")[0].status == pb.StatusCode_OK
                assert view(watch(a), PASS).close_time == int((cutoff - timedelta(seconds=1)).timestamp()) * 1000
                assert not opening(first_id) and not shop_info(a).grids
                with game.lock, db.conn:
                    db.conn.executemany("INSERT INTO player_kv VALUES(?,?,?,?)", [
                        (player, "pass_xp", str(first_id), 4000),
                        (player, "pass_card", str(first_id), 1),
                        (premium_player, "private_pass", str(first_id), 1),
                        (premium_player, "shop_buy", f"{first_shop}:p", 1),
                    ])
                    db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,'pass_level',?)",
                                    (player, f"{first_id}:1:free"))
                    db.set_item_detail(player, make_item(128, 2, player).SerializeToString(), 128)

                moment[0] = cutoff
                frames = watch(a)
                assert first_id in toggled(frames, True) and PASS in toggled(frames, False)
                info = view(frames, first_id)
                assert not info.has_buy and info.total_exp == 0 and not info.free_lv_reward_lst
                assert info.open_time == int(cutoff.timestamp()) * 1000
                assert info.close_time == int((cutoff + first_duration - timedelta(seconds=1)).timestamp()) * 1000
                assert not view(watch(b), first_id).has_buy
                assert shop_info(b).grids[0].buy_times == 0
                assert not opening(PASS) and buy_level(a, TEMPLATE).status == pb.StatusCode_Activity_Close
                assert first_tier(a).status == pb.StatusCode_BattlePass_LevelLimit
                assert first_daily(a).add_exp == 200
                assert first_daily(a).status == pb.StatusCode_BattlePass_QuestRewarded
                assert buy_level(a, first_id).battle_pass_lv == 1
                assert first_tier(a).status == pb.StatusCode_OK
                assert first_tier(a).status == pb.StatusCode_BattlePass_LvRewarded
                assert ask(a, "ItemUse", item_id=128, num=1)[0].status == pb.StatusCode_OK
                assert ask(a, "ItemUse", item_id=128, num=1)[0].status == pb.StatusCode_BattlePass_HasBuy
                with game.lock, db.conn:
                    assert balance(player, 128).main_item.base_item.num == 1
                    assert claim(player, first_shop, 1, "rotated-pass-after-card")[0] == pb.StatusCode_BattlePass_HasBuy
                    assert claim(premium_player, first_shop, 1, "first-rotated-pass-purchase")[0] == pb.StatusCode_OK
                    cycle = rotation_key(opening(first_id))
                    old_mail = pb.MailBriefData(send_time=int(moment[0].timestamp()))
                    assert settle(premium_player, old_mail, [str(first_shop), "1"])[0] == pb.StatusCode_Activity_Close
                    assert settle(premium_player, old_mail, [str(first_shop), "1", cycle])[0] == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                assert shop_info(b).grids[0].buy_times == 1

                second_start = cutoff + first_duration
                moment[0] = second_start
                assert 10010 in toggled(watch(a), True)
                assert buy_level(a, first_id).status == pb.StatusCode_Activity_Close
                assert buy_level(a, 10010).status == pb.StatusCode_OK

                moment[0] = cutoff + (cutoff - stock_start)
                latest = view(watch(a), first_id)
                assert not latest.has_buy and latest.total_exp == 0 and not latest.free_lv_reward_lst
                assert first_daily(a).add_exp == 200
                assert ask(a, "ItemUse", item_id=128, num=1)[0].status == pb.StatusCode_OK
                assert shop_info(b).grids[0].buy_times == 0
                with game.lock:
                    assert db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='pass_xp' AND k=?",
                                           (player, str(first_id))).fetchone()[0] == 4000
        finally:
            game.stop()
    print("PASS recurring pass calendar, wire transitions, fresh XP and reward receipts, premium and mailbox isolation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        run(root, args.resources)
        rotation = root / "rotation"
        rotation.mkdir()
        check_rotation(rotation, args.resources)
