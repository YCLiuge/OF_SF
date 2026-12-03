"""Native regressions for periodic goals, shop slots, subscription limits and item replays."""
import argparse
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
import private_battle_pass as battle_pass
from private_dungeons import save
from private_inventory import replace_slots, slots
import private_shop as shop
from test_game_realm import join_after_intro, login, next_msg
from test_native_gacha import call
from utils import db
from utils.pb_create import make_item
from utils.res_loader import res


def run(root, resources):
    identities = LocalIdentity(root / "identity.sqlite3")
    profile = identities.create_profile("结算回归")
    guest = identities.create_profile("场景回归")
    game = LocalGameService(identities, root, resources, port=0)
    sequence = count(300)
    instant = datetime(2026, 11, 24, 12, tzinfo=shop.CN)

    def request(sock, name, **values):
        return call(sock, name, next(sequence), **values)

    def stock(player, item, quantity):
        db.set_item_detail(player, make_item(item, quantity, player).SerializeToString(), item)

    game.start()
    try:
        with patch.object(shop, "now", return_value=instant):
            first, _, pid = login(game.port, identities.issue_ticket(*profile))
            with first:
                join_after_intro(first)
                with game.lock, db.conn:
                    for template, amount in ((101, 100000), (6036, 50)):
                        stock(pid, template, amount)
                    for dungeon in (9710301, 9720301, 9730301):
                        save(pid, pb.DungeonData(dungeon_id=dungeon, finish_times=1))
                shop_data = request(first, "ShopInfo", shop_id=20600)
                grids = [row for row in shop_data.grids if 12 <= row.grid_id <= 19]
                assert len({row.pool_index for row in grids}) == 8
                goods = res.index("Shop", "pool")[20611]["items"]
                template = next(row["item_i_d"] for row in goods if row["index"] == grids[0].pool_index)
                assert request(first, "ShopBuy", shop_id=20600, grid_id=12, item_id=template,
                               buy_times=1).status == pb.StatusCode_OK
                board = request(first, "ShopInfo", shop_id=20600)
                assert [row.buy_times for row in board.grids if 12 <= row.grid_id <= 19] == [1] + [0] * 7

                row = res.index("Activity", "activity")[260815070]
                goals = {g["achieve_i_d"]: (g, period) for g, _, period in
                         battle_pass._goals(battle_pass._template(row), instant)}

                def progress(key):
                    with game.lock:
                        goal, period = goals[key]
                        return battle_pass._progress(pid, row, goal, period, instant)

                assert progress(80200101) == 0
                for _ in range(3):
                    assert request(first, "DungeonEnter", dungeon_id=11101, char1=101001).status == pb.StatusCode_OK
                    assert request(first, "DungeonFinish").status == pb.StatusCode_OK
                    assert request(first, "DungeonFinish").status == pb.StatusCode_OK
                    assert request(first, "DungeonExit").status == pb.StatusCode_OK
                assert progress(80200101) == 3
                assert request(first, "ShopBuy", shop_id=11000, grid_id=11, item_id=5011011,
                               buy_times=400).status == pb.StatusCode_OK
                assert progress(80200202) == 50000
                paid = request(first, "GetActivityBattlePassQuestReward", activity_battle_pass_id=row["i_d"],
                               achieve_id=80200202)
                assert paid.status == pb.StatusCode_OK and paid.add_exp == 900

                with game.lock, db.conn:
                    stock(pid, 31101, 3)
                    stock(pid, 111, 0)
                    char = pb.Character.FromString(db.get_characters(pid, 101001)[0])
                    char.star = 4
                    db.set_character(pid, char.character_id, char.SerializeToString())
                packet = next(sequence)
                upgraded = call(first, "CharacterStarUp", packet, char_id=101001)
                assert upgraded.status == pb.StatusCode_OK and upgraded.star == 5
                assert [(item.main_item.item_id, item.main_item.base_item.num) for item in upgraded.items] == [(111, 6)]
                assert call(first, "CharacterStarUp", packet, char_id=101001) == upgraded
                second, _, _ = login(game.port, identities.issue_ticket(*guest))
                with second:
                    _, world = join_after_intro(second)
                    actor = next(player for player in world.data.players if player.player_id == pid)
                    assert actor.team.char1.char_star == 5

                def set_slots(templates):
                    held = {}
                    for slot, template in enumerate(templates, 1):
                        item = make_item(template, 1, pid)
                        item.pack_type = pb.ItemDetail.PackType_TempPack
                        item.main_item.temp_pack_index = slot
                        held[slot] = item
                    replace_slots(pid, held)

                with game.lock, db.conn:
                    set_slots((191, 192))
                packet = next(sequence)
                diff = call(first, "TempPackItemDrop", packet, index=1)
                assert [item.item_id for item in diff.temp_pack.item_infos] == [192]
                assert call(first, "TempPackItemDrop", packet, index=1) == diff
                with game.lock, db.conn:
                    assert [item.main_item.item_id for item in slots(pid).values()] == [192]
                    set_slots((191, 192))
                    stock(pid, 191, 0)
                    stock(pid, 192, (1 << 63) - 1)
                assert request(first, "TempPackItemStore").status == pb.StatusCode_Item_Get_Fail
                with game.lock, db.conn:
                    assert shop.balance(pid, 191).main_item.base_item.num == 0
                    assert shop.balance(pid, 192).main_item.base_item.num == (1 << 63) - 1
                    assert list(slots(pid)) == [1, 2]
                    stock(pid, 192, 0)
                assert request(first, "TempPackItemStore").status == pb.StatusCode_OK

                with game.lock, db.conn:
                    before = shop.balance(pid, 108).main_item.base_item.num
                    stamp = int(instant.timestamp())
                    db.conn.execute("""INSERT INTO month_card(player_id,over_due_time,reward_days) VALUES(?,?,0)
                        ON CONFLICT(player_id) DO UPDATE SET over_due_time=excluded.over_due_time""",
                                    (pid, stamp + 150 * 86400))
                    day = (instant - timedelta(hours=4)).date().isoformat()
                    db.conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,'private_month_day',?,1)", (pid, day))
                for success in (True, False):
                    assert request(first, "UseRedemptionCode", code="OFMONTH").status == pb.StatusCode_OK
                    mails = request(first, "GetMails").mails
                    mail = next(x for x in mails if x.title == "月卡 · 30天" and x.mail_state != pb.MailState_CLAIMED)
                    answer = request(first, "OperateMails", operate_type=pb.MailOperateType_CLAIM, mail_id=mail.mail_id)
                    expected = pb.StatusCode_OK if success else pb.StatusCode_MOON_CARD_DAYS_LIMIT
                    assert answer.status == expected, pb.StatusCode.Name(answer.status)
                    if success:
                        notice = next_msg(first, MsgId.MonthCardNotice, pb.MonthCardNotice)
                        assert notice.is_reward_today and notice.over_due_time == stamp + 180 * 86400, notice
                    else:
                        remaining = request(first, "GetMails").mails
                        assert any(x.mail_id == mail.mail_id and x.mail_state != pb.MailState_CLAIMED
                                   for x in remaining)
                with game.lock:
                    assert db.get_month_card_over_due_time(pid) == stamp + 180 * 86400
                    assert shop.balance(pid, 108).main_item.base_item.num == before + 300
    finally:
        game.stop()
    print("PASS independent shop slots, pass period goals, full-star exchange, scene refresh, bag replay and overflow, month card limit and daily claim state.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", required=True, type=Path)
    with TemporaryDirectory() as temp:
        run(Path(temp), parser.parse_args().resources)
