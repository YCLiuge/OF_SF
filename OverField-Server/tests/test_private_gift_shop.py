"""Probe the real private gift catalog and native game messages without a payment network."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import encode
from local_identity import LocalIdentity
from test_game_realm import join, login, next_msg
from test_observed_initialization import call
from utils import db
from private_shop import balance
import private_gifts


def run(root, resources):
    identity=LocalIdentity(root/"identity.sqlite3")
    accounts=[identity.create_profile(n) for n in ("礼包测试甲","礼包测试乙")]
    game=LocalGameService(identity,root,resources,port=0)
    def connect(i):
        sock,_,pid=login(game.port,identity.issue_ticket(*accounts[i]))
        join(sock)
        return sock,pid
    def coins(pid):
        with game.lock:
            detail=balance(pid,108)
            return detail.main_item.base_item.num if detail else 0
    def click(sock, grid, packet):
        req=pb.CreatePayOrderReq(shop_id=100,grid_id=grid)
        sock.sendall(encode(MsgId.CreatePayOrderReq,req.SerializeToString(),packet))
        response=next_msg(sock,MsgId.CreatePayOrderRsp,pb.CreatePayOrderRsp)
        assert response.status==pb.StatusCode_Not_Payment and not response.order_id and not response.result_str
        return next_msg(sock,MsgId.PaySendGoodsNotice,pb.PaySendGoodsNotice)
    game.start()
    try:
        first,player=connect(0)
        other,second=connect(1)
        with first,other:
            # The November desktop shop is closed locally. Native mailbox grants also work on that client.
            from datetime import datetime
            from unittest.mock import patch
            import private_shop
            from test_native_gacha import call as send
            with patch.object(private_shop, "now", return_value=datetime(2026, 11, 15, 12, tzinfo=private_shop.CN)):
                assert send(other, "ShopInfo", 40, shop_id=200).status == pb.StatusCode_OK
                for packet, code in enumerate(("OFPASS", "OFGEMS", "OFMONTH", "OFSALE", "OFMONTH"), 41):
                    result = send(other, "UseRedemptionCode", packet, code=code)
                    assert result.status == pb.StatusCode_OK, (code, pb.StatusCode.Name(result.status))
                box = send(other, "GetMails", 46).mails
                offers = {m.title: m for m in box if m.sender == "区服免费商店" and m.items}
                assert len(offers) == 23 and len([m for m in box if m.title == "免费商店领取指南"]) == 1
                assert not any(m.sender == "区服免费商店" for m in send(first, "GetMails", 46).mails)
                # Even a collected archived offer must never expose its preview as a real mail attachment.
                old = offers["月卡 · 30天"]
                with game.lock, db.conn:
                    old.send_time -= 3 * 86400
                    old.collect_status = True
                    old.overdue_day = 1
                    db.set_mail(second, old.mail_id, old.SerializeToString())
                assert send(other, "UseRedemptionCode", 58, code="OFMONTH").status == pb.StatusCode_OK
                renewed = send(other, "GetMails", 59).mails
                month = next(m.mail_id for m in renewed if m.title == old.title and m.mail_id != old.mail_id)
                assert send(other, "OperateMails", 60, operate_type=pb.MailOperateType_CLAIM, mail_id=old.mail_id).status == pb.StatusCode_MAIL_NO_REWARD
                # Operator schedules are authoritative even if a player holds an unclaimed letter.
                pass_id = offers["高级通行证 2026-11-01"].mail_id
                before = coins(second)
                with patch.object(private_shop, "now", return_value=datetime(2035, 1, 1, 12, tzinfo=private_shop.CN)):
                    expired = send(other, "OperateMails", 61, operate_type=pb.MailOperateType_CLAIM, mail_id=pass_id)
                    assert expired.status == pb.StatusCode_Activity_Close and coins(second) == before
                assert send(other, "UseRedemptionCode", 62, code="OFPASS").status == pb.StatusCode_OK
                offers.update({m.title: m for m in send(other, "GetMails", 63).mails
                               if m.title.startswith("高级通行证") and m.mail_state != pb.MailState_CLAIMED})
                assert offers["高级通行证 2026-11-01"].mail_id != pass_id
                reply = send(other, "OperateMails", 47, operate_type=pb.MailOperateType_CLAIM, mail_id=month)
                assert reply.status == pb.StatusCode_OK and coins(second) == before + 300
                assert send(other, "OperateMails", 48, operate_type=pb.MailOperateType_CLAIM, mail_id=month).status == pb.StatusCode_MAIL_NO_REWARD
                assert send(other, "MonthCardReward", 49).status == pb.StatusCode_OK
                for packet, title in enumerate(("菱石 ×60", "花之时", "高级通行证 2026-11-01"), 50):
                    offer = offers[title]
                    purchase = send(other, "OperateMails", packet, operate_type=pb.MailOperateType_CLAIM, mail_id=offer.mail_id)
                    assert purchase.status == pb.StatusCode_OK
                    if title.startswith("高级通行证"):
                        assert [(r.main_item.item_id, r.main_item.base_item.num) for r in purchase.claim_result] == [(108, 680)]
                assert coins(second) == before + 300 + 120 + 680
                with game.lock, db.conn:
                    from private_battle_pass import LEVEL_GATED_PURCHASE
                    assert db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='private_pass' AND k='10190'", (second,)).fetchone()[0] == LEVEL_GATED_PURCHASE
                    assert private_gifts.claim(second,300,1,uuid4().hex)[0] == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                season = 260815070
                tier = "GetActivityBattlePassLevelReward"
                locked = send(other, tier, 70, activity_battle_pass_id=season, level=1)
                assert locked.status == pb.StatusCode_BattlePass_LevelLimit and not locked.rewards
                empty = send(other, tier, 71, activity_battle_pass_id=season)
                assert empty.status == pb.StatusCode_OK and not empty.rewards
                level = send(other, "ActivityBattlePassBuyExp", 72, activity_battle_pass_id=season)
                assert level.status == pb.StatusCode_OK and level.battle_pass_lv == 1
                locked = send(other, tier, 73, activity_battle_pass_id=season, level=2)
                assert locked.status == pb.StatusCode_BattlePass_LevelLimit and not locked.rewards
                earned = send(other, tier, 74, activity_battle_pass_id=season)
                assert earned.status == pb.StatusCode_OK
                assert [reward.main_item.item_id for reward in earned.rewards] == [101, 4201072]
                repeat = send(other, tier, 75, activity_battle_pass_id=season, level=1)
                assert repeat.status == pb.StatusCode_BattlePass_LvRewarded and not repeat.rewards
                assert send(other, "UseRedemptionCode", 55, code="OFPASS").status == pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                # A failed ordinary attachment rolls back every preceding shop gift in a bulk operation.
                with game.lock, db.conn:
                    db.conn.execute("DELETE FROM mail WHERE player_id=? AND mail_id=1", (second,))
                    broken = pb.MailBriefData(mail_id=20000, title="fixture")
                    broken.items.add(item_id=0xffffffff, num=1)
                    db.set_mail(second,20000,broken.SerializeToString())
                before = coins(second)
                assert send(other,"OperateMails",56,operate_type=pb.MailOperateType_CLAIM_ALL).status == pb.StatusCode_CFG_NOT_FOUND
                assert coins(second) == before
                with game.lock, db.conn:
                    db.del_mail(second,20000)
                assert send(other,"OperateMails",57,operate_type=pb.MailOperateType_CLAIM_ALL).status == pb.StatusCode_OK
                assert coins(second) > before
            original,unrelated=coins(player),coins(second)
            result=click(first,1,32)
            assert result.shop_id==100 and result.grids.grid_id==1 and coins(player)==original+120
            click(first,1,32)
            assert coins(player)==original+120 and coins(second)==unrelated
            click(first,1,33)
            assert coins(player)==original+180
            # Targeted foreign gifts and a fabricated pool cannot modify either balance.
            for invalid in ({"to_player_id":second},{"pool_id":999999}):
                reply=call(first,"CreatePayOrder",shop_id=100,grid_id=1,**invalid)
                assert reply.status!=pb.StatusCode_OK and not reply.order_id
            with game.lock,db.conn:
                catalog=private_gifts.catalog()
                assert len(catalog) >= 99 and all(row["title"] and row["section"] for row in catalog)
                seen_pools = set()
                for entry in catalog:
                    status, delivery, _, _ = private_gifts.claim(player, entry["shop"], entry["grid"], uuid4().hex)
                    offer = (entry["shop"], entry["grid"])
                    if entry["shop"] == 400 and entry["pool"] in seen_pools:
                        assert status in (pb.StatusCode_OK, pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT), offer
                    elif 10000 <= entry["shop"] <= 10005:
                        assert status == pb.StatusCode_OK and not delivery.items, offer
                    else:
                        assert status == pb.StatusCode_OK and delivery.items, (offer, pb.StatusCode.Name(status))
                    seen_pools.add(entry["pool"])
                receipt=uuid4().hex
                assert private_gifts.claim(player,100,2,receipt)[0]==pb.StatusCode_OK
                consistent=coins(player)
            assert call(first,"MonthCardReward").status==pb.StatusCode_OK
            assert call(first,"MonthCardReward").status==pb.StatusCode_MOON_CARD_DAYS_LIMIT
        game.stop()
        game.start()
        first,player=connect(0)
        with first,game.lock,db.conn:
            assert private_gifts.claim(player,100,2,receipt)[0]==pb.StatusCode_OK
            assert coins(player)==consistent
            assert private_gifts.claim(player,100,3,receipt)[0]==pb.StatusCode_BAD_REQ
        print(f"PASS {len(catalog)} native private gift listings, first bonuses, daily card, replay, isolation and restart.")
    finally:
        game.stop()


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as temp:
        run(Path(temp),parser.parse_args().resources)
