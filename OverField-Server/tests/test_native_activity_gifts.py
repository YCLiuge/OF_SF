"""Exercise staged entitlements and authored rewards for all six PC activity gifts."""
import argparse
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
import private_gifts
from private_shop import CN
from private_events import settings as stock_settings
from realm_plaza import KOI
from test_game_realm import join, login, next_msg
from test_native_events import rpc
from utils import db


EDITIONS = {
    10000: (3001, 3001, [
        {110: 5, 10810: 1, 180: 3}, {110: 5, 401: 10, 109: 1000}, {107: 3000, 492: 1, 482: 1}
    ]),
    10001: (3002, 3002, [{110: 1}] * 7),
    10002: (3003, 3003, [{110: 1}] * 7),
    10003: (3004, 3004, [{4200762: 1, 4200763: 1}]),
    10004: (260212111, 3005, [{4200702: 1, 4200703: 1}]),
    10005: (260212110, 3006, [{110: 1}] * 7),
}


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    slots = [identity.create_profile(name) for name in ("活动礼包甲", "活动礼包乙")]
    game = LocalGameService(identity, state, resources, port=0)
    clock = [datetime(2026, 12, 3, 3, 59, 59, tzinfo=CN)]
    packets = count(100)
    calendar = {"events": [
        {"id": activity, "enabled": True, "opens_at": "2026-12-02 05:00:00",
         "closes_at": "2026-12-22 23:59:59"}
        for activity in (*[edition[0] for edition in EDITIONS.values()], KOI)
    ]}

    def connect(slot):
        sock, _, player = login(game.port, identity.issue_ticket(*slots[slot]))
        join(sock)
        return sock, player

    def call(sock, name, packet=None, **fields):
        return rpc(sock, name, next(packets) if packet is None else packet, **fields)[0]

    def purchase(sock, board, packet=None):
        return call(sock, "CreatePayOrder", packet, shop_id=board, grid_id=1)

    def reward(sock, activity, template, day, packet=None):
        return call(sock, "ActivityGiftReward", packet, activity_id=activity, achieve_id=80000000 + template * 100 + day)

    def receipt(sock):
        return next_msg(sock, MsgId.PaySendGoodsNotice, pb.PaySendGoodsNotice)

    def goods(reply):
        return {r.main_item.item_id: r.main_item.base_item.num if r.main_item.HasField("base_item") else 1
                for r in reply.rewards}

    def catalog():
        with game.lock:
            return {offer["shop"] for offer in private_gifts.catalog()}

    def virtual(player, board, grid, request=None):
        with game.lock, db.conn:
            return private_gifts.claim(player, board, grid, request or uuid4().hex)

    overrides = {}

    def fixture_settings(*args, **kwargs):
        return {**stock_settings(*args, **kwargs), **overrides}

    with patch("private_shop.now", side_effect=lambda: clock[0]), patch(
            "private_events.settings", side_effect=fixture_settings):
        game.start()
        try:
            a, player = connect(0)
            b, other = connect(1)
            with a, b:
                unknown_pass = next(s for s in range(100000, 100200, 10) if s not in catalog())
                assert virtual(player, unknown_pass, 1)[0] == pb.StatusCode_Activity_Close
                assert set(EDITIONS) & catalog() == {10000}
                assert not call(a, "ShopInfo", shop_id=10001).grids
                assert purchase(a, 10001).status == pb.StatusCode_Activity_Close
                with game.lock:
                    assert not db.conn.execute("SELECT 1 FROM private_gift_claims WHERE player=?", (player,)).fetchone()

                overrides.update((event["id"], event) for event in calendar["events"])
                assert set(EDITIONS) <= catalog()
                first_packet = next(packets)
                for board, (activity, template, stages) in EDITIONS.items():
                    assert call(a, "ShopInfo", shop_id=board).grids[0].buy_times == 0
                    assert reward(a, activity, template, 1).status == pb.StatusCode_FAIL
                    packet = first_packet if board == 10000 else next(packets)
                    assert purchase(a, board, packet).status == pb.StatusCode_Not_Payment
                    notice = next_msg(a, MsgId.ActivityGiftBuyNotice, pb.ActivityGiftBuyNotice)
                    assert notice.activity_gift_id == template
                    view = next_msg(a, MsgId.ActivityGiftDataNotice, pb.ActivityGiftDataNotice)
                    assert len(view.info) == 1 and view.info[0].activity_id == activity and view.info[0].has_buy
                    assert not view.info[0].rewarded_id_lst and all(q.count == 1 for q in view.quest_info_lst)
                    delivery = receipt(a)
                    assert delivery.shop_id == board and delivery.grids.buy_times == 1
                    # The separately active koi campaign awards ticket 6044 every 20 currency units.
                    immediate = {r.main_item.item_id: r.main_item.base_item.num for r in delivery.items}
                    assert immediate == ({6044: 1} if board in (10002, 10004, 10005) else {}), (board, delivery)
                    assert call(a, "ShopInfo", shop_id=board).grids[0].buy_times == 1
                    assert purchase(a, board).status == pb.StatusCode_ActivityGift_HasBuy
                    if len(stages) > 1:
                        assert reward(a, activity, template, 2).status == pb.StatusCode_FAIL
                    assert reward(b, activity, template, 1).status == pb.StatusCode_FAIL
                    assert call(b, "ShopInfo", shop_id=board).grids[0].buy_times == 0
                    if board == 10000:
                        first_receipt = delivery

                assert reward(a, 3001, 3002, 1).status == pb.StatusCode_BAD_REQ
                for day in range(1, 8):
                    for activity, template, stages in EDITIONS.values():
                        if day > len(stages):
                            continue
                        packet = next(packets)
                        result = reward(a, activity, template, day, packet)
                        assert result.status == pb.StatusCode_OK and goods(result) == stages[day - 1], result
                        assert reward(a, activity, template, day, packet) == result
                        repeat = reward(a, activity, template, day)
                        assert repeat.status == pb.StatusCode_ActivityGift_Rewarded and not repeat.rewards
                    clock[0] += timedelta(seconds=1) if day == 1 else timedelta(days=1)

                # Retail shop grid aliases share their finite pool allowance.
                key = uuid4().hex
                status, offer, _, _ = virtual(player, 400, 70, key)
                assert status == pb.StatusCode_OK
                assert virtual(player, 400, 70, key)[1] == offer
                assert virtual(player, 400, 70)[0] == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                assert virtual(player, 400, 102)[0] == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                assert virtual(other, 400, 102)[0] == pb.StatusCode_OK
                assert virtual(player, 400, 5)[0] == pb.StatusCode_OK
                assert virtual(player, 400, 5)[0] == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                clock[0] += timedelta(days=1)
                assert virtual(player, 400, 5)[0] == pb.StatusCode_OK

                overrides.update((event["id"], {**event, "enabled": False}) for event in calendar["events"])
                assert not set(EDITIONS) & catalog()
                assert purchase(a, 10000, first_packet).status == pb.StatusCode_Not_Payment
                assert receipt(a) == first_receipt
                assert not call(a, "ShopInfo", shop_id=10000).grids
                assert reward(a, 3001, 3001, 1).status == pb.StatusCode_Activity_Close
        finally:
            game.stop()

        overrides.update((event["id"], event) for event in calendar["events"])
        game.start()
        try:
            a, _ = connect(0)
            with a:
                for board, (activity, template, stages) in EDITIONS.items():
                    assert purchase(a, board).status == pb.StatusCode_ActivityGift_HasBuy
                    assert reward(a, activity, template, len(stages)).status == pb.StatusCode_ActivityGift_Rewarded
        finally:
            game.stop()
    print("PASS six concurrent gift entitlements, 26 exact authored rewards, login rollover, storefront limits and replay.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    with TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().resources)
