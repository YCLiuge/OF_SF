"""Exercise activation and one-click claiming over the retail TCP messages."""
import argparse
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode, receive
from local_identity import LocalIdentity
import private_gifts
from private_shop import CN, balance
from realm_events import configure
from test_game_realm import login
from test_native_battle_pass import PASS, TEMPLATE
from utils import db
from utils.pb_create import make_item
from utils.res_loader import res


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    slot = identity.create_profile("激活卡测试")
    game = LocalGameService(identity, state, resources, port=0)
    clock = [datetime(2026, 11, 26, 12, tzinfo=CN)]
    sequence = count(80)

    def request(sock, name, packet=None, **fields):
        packet = next(sequence) if packet is None else packet
        message = getattr(pb, name + "Req")(**fields)
        sock.sendall(encode(getattr(MsgId, name + "Req"), message.SerializeToString(), packet))
        notices = {}
        for _ in range(200):
            header, payload = receive(sock)
            if header.msg_id == getattr(MsgId, name + "Rsp") and header.packet_id == packet:
                return getattr(pb, name + "Rsp").FromString(payload), notices
            if header.msg_id in (MsgId.MonthCardNotice, MsgId.ActivityBattlePassInfoNotice):
                notices[header.msg_id] = payload
        raise AssertionError(name)

    def amount(player, item):
        detail = balance(player, item)
        return detail.main_item.base_item.num if detail and detail.main_item.HasField("base_item") else 0

    with patch("private_shop.now", side_effect=lambda: clock[0]):
        game.start()
        try:
            sock, _, player = login(game.port, identity.issue_ticket(*slot))
            with sock:
                request(sock, "PlayerMainData")
                with game.lock, db.conn:
                    for item in (127, 128, 129, 130):
                        db.set_item_detail(player, make_item(item, 10, player).SerializeToString(), item)
                    db.conn.execute("INSERT INTO player_kv VALUES(?,'pass_xp',?,2000)", (player, str(PASS)))
                    currency = amount(player, 108)
                first, notices = request(sock, "ItemUse", 70, item_id=127, num=2)
                assert first.status == pb.StatusCode_OK
                monthly = pb.MonthCardNotice.FromString(notices[MsgId.MonthCardNotice])
                first_expiry = int((clock[0] + timedelta(days=60)).timestamp())
                assert monthly.over_due_time == first_expiry and not monthly.is_reward_today
                replay, _ = request(sock, "ItemUse", 70, item_id=127, num=2)
                assert first == replay
                with game.lock:
                    assert amount(player, 127) == 8 and amount(player, 108) == currency
                    assert db.get_month_card_over_due_time(player) == first_expiry
                assert request(sock, "MonthCardReward")[0].status == pb.StatusCode_OK
                assert request(sock, "MonthCardReward")[0].status == pb.StatusCode_MOON_CARD_DAYS_LIMIT
                _, notices = request(sock, "ItemUse", item_id=127, num=1)
                renewed = pb.MonthCardNotice.FromString(notices[MsgId.MonthCardNotice])
                assert renewed.is_reward_today and renewed.over_due_time == first_expiry + 30 * 86400
                assert request(sock, "ItemUse", item_id=127, num=4)[0].status == pb.StatusCode_MOON_CARD_DAYS_LIMIT
                for item in (129, 130):
                    assert request(sock, "ItemUse", item_id=item, num=1)[0].status == pb.StatusCode_BAD_REQ
                assert request(sock, "ItemUse", item_id=128, num=2)[0].status == pb.StatusCode_BAD_REQ
                _, notices = request(sock, "ItemUse", item_id=128, num=1)
                info = pb.ActivityBattlePassInfoNotice.FromString(notices[MsgId.ActivityBattlePassInfoNotice]).info[0]
                assert info.activity_id == PASS and info.has_buy and info.level == 2 and not info.payment_lv_reward_lst
                assert request(sock, "ItemUse", item_id=128, num=1)[0].status == pb.StatusCode_BattlePass_HasBuy
                with game.lock:
                    assert [amount(player, item) for item in (127, 128, 129, 130)] == [7, 9, 10, 10]
                    assert amount(player, 108) == currency
                    template = res.index("BattlePass", "battle_pass")[TEMPLATE]
                    board = template["shop_i_d"]
                    offer = next(e for e in private_gifts.catalog() if e["shop"] == board)
                    assert private_gifts.claim(player, board, offer["grid"], "activation-repeated-shop-claim")[0] == pb.StatusCode_BattlePass_HasBuy
                locked, _ = request(sock, "GetActivityBattlePassLevelReward", activity_battle_pass_id=PASS, level=3)
                assert locked.status == pb.StatusCode_BattlePass_LevelLimit
                awarded, notices = request(sock, "GetActivityBattlePassLevelReward", activity_battle_pass_id=PASS,
                                           is_get_free_reward=True)
                assert awarded.status == pb.StatusCode_OK and len(awarded.rewards) == 4
                info = pb.ActivityBattlePassInfoNotice.FromString(notices[MsgId.ActivityBattlePassInfoNotice]).info[0]
                assert set(info.payment_lv_reward_lst) == {1, 2} and set(info.free_lv_reward_lst) == {1, 2}
                again, _ = request(sock, "GetActivityBattlePassLevelReward", activity_battle_pass_id=TEMPLATE,
                                   is_get_free_reward=True)
                assert again.status == pb.StatusCode_OK and not again.rewards
                configure(state, {"mode":"calendar", "events":[
                    {"id":PASS, "enabled":False, "opens_at":None, "closes_at":None}]})
                assert request(sock, "ItemUse", item_id=128, num=1)[0].status == pb.StatusCode_Activity_Close
                with game.lock:
                    assert amount(player, 128) == 9
        finally:
            game.stop()
    print("PASS native card use, live entitlement notices, daily reward, duplicate protection and both tracks.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as path:
        run(Path(path), parser.parse_args().resources)
