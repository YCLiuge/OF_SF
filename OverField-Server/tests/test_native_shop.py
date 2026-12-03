"""Run PC ShopInfo -> ShopBuy -> inventory across two authenticated roles and a restarted realm."""
import argparse
from contextlib import closing
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService,MsgId,pb
from local_game_wire import encode,receive
from local_identity import LocalIdentity
from test_game_realm import join,login
from test_observed_initialization import call


def run(root,resources):
    identity=LocalIdentity(root/"identity.sqlite3")
    accounts=[identity.create_profile(n) for n in ("集市一","集市二")]
    game=LocalGameService(identity,root,resources,port=0)
    stamp=[datetime(2026,11,24,13,tzinfo=timezone(timedelta(hours=8)))]
    def connect(i):
        sock,_,pid=login(game.port,identity.issue_ticket(*accounts[i]))
        join(sock)
        return sock,pid
    def inventory(pid,template):
        with closing(sqlite3.connect(root/"game.sqlite")) as dbc:
            line=dbc.execute("SELECT item_detail_blob FROM items WHERE player_id=? AND item_id=?",(pid,template)).fetchone()
            return pb.ItemDetail.FromString(line[0]).main_item.base_item.num if line else 0
    def fixture_coins(pid,item,amount):
        from utils import db
        from utils.pb_create import make_item
        with game.lock,db.conn:
            db.set_item_detail(pid,make_item(item,amount,pid).SerializeToString(),item)
    def purchase(s,packet,shop,grid,quantity,item=0):
        req=pb.ShopBuyReq(shop_id=shop,grid_id=grid,buy_times=quantity,item_id=item)
        s.sendall(encode(MsgId.ShopBuyReq,req.SerializeToString(),packet))
        for _ in range(100):
            head,body=receive(s)
            if head.packet_id==packet and head.msg_id==MsgId.ShopBuyRsp:
                return pb.ShopBuyRsp.FromString(body)
        raise AssertionError("missing shop receipt")
    def deltas(response):
        return {d.main_item.item_id:d.main_item.base_item.num for d in response.items}
    def open_box(sock, packet, item, quantity, choice=0):
        from test_native_gacha import call as request
        return request(sock, "ItemUse", packet, item_id=item, num=quantity, choose_item_id=choice)
    game.start()
    try:
        with patch("private_shop.now",side_effect=lambda:stamp[0]):
            a,owner=connect(0)
            b,other=connect(1)
            with a,b:
                for player in (owner,other):
                    fixture_coins(player,101,500)
                fixture_coins(owner,102,200)
                fixture_coins(owner,108,0)
                board=call(a,"ShopInfo",shop_id=11000)
                assert board.grids[0].pool_id==11001 and board.grids[0].buy_times==0
                coins,material=inventory(owner,101),inventory(owner,5011001)
                sale=purchase(a,60,11000,1,3,5011001)
                assert sale.status==pb.StatusCode_OK and sale.grids.buy_times==3
                assert deltas(sale)=={5011001:30}
                assert purchase(a,60,11000,1,3,5011001)==sale
                assert inventory(owner,101)==coins-30 and inventory(owner,5011001)==material+30
                for packet,grid,qty,item in ((61,1,0,0),(62,1,1001,0),(63,1,1,5011002),(64,65535,1,0)):
                    assert purchase(a,packet,11000,grid,qty,item).status!=pb.StatusCode_OK
                assert inventory(owner,101)==coins-30 and call(a,"ShopInfo",shop_id=11000).grids[0].buy_times==3
                assert purchase(a,65,100,1,1).status==pb.StatusCode_MODULE_CLOSE
                assert purchase(a,66,11000,1,100).status==pb.StatusCode_ITEM_NOT_ENOUGH
                assert call(b,"ShopInfo",shop_id=11000).grids[0].buy_times==0 and inventory(other,101)==coins
                assert purchase(a,67,11000,1,1).grids.buy_times==4
                gift=purchase(a,68,400,1,1)
                assert gift.status==pb.StatusCode_OK and deltas(gift)=={190:2,101:1000,1501:2},gift
                assert purchase(a,69,400,1,1).status==pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                assert purchase(b,70,400,1,1).status==pb.StatusCode_OK
                # The star shop's outer product is unwrapped on purchase. Only
                # opening its stocked box should create the actual poster instances.
                fixture_coins(owner, 111, 60)
                fixture_coins(other, 111, 11)
                assert purchase(b, 101, 600, 33, 1, 6025020).status == pb.StatusCode_ITEM_NOT_ENOUGH
                gift_ii = purchase(a, 102, 600, 33, 2, 6025020)
                assert gift_ii.status == pb.StatusCode_OK and gift_ii.grids.buy_times == 2
                assert deltas(gift_ii) == {6025030: 2} and inventory(owner, 111) == 36
                assert purchase(a, 103, 600, 31, 1, 6025000).status == pb.StatusCode_OK
                assert purchase(a, 102, 600, 33, 2, 6025020) == gift_ii
                assert inventory(owner, 111) == 24 and inventory(owner, 6025030) == 2
                assert open_box(a, 104, 6025030, 1, choice=10090).status == pb.StatusCode_BAD_REQ
                with patch("private_poster_gifts.choice", side_effect=(10090, 10100)) as roll:
                    opened = open_box(a, 105, 6025030, 2)
                    assert opened.status == pb.StatusCode_OK and roll.call_count == 2
                    assert set(roll.call_args.args[0]) == {10090, 10010, 10100, 10240, 10350}
                assert {x.main_item.item_id for x in opened.items} == {10090, 10100}
                posters = [x.main_item.poster.instance_id for x in opened.items]
                assert len(posters) == len(set(posters)) == 2 and all(posters)
                assert open_box(a, 106, 6025010, 1).status == pb.StatusCode_OK
                assert open_box(a, 105, 6025030, 2) == opened and inventory(owner, 6025030) == 0
                fixture_coins(owner, 6025030, 0xffffffff)
                assert purchase(a, 107, 600, 33, 1, 6025020).status == pb.StatusCode_CFG_NOT_FOUND
                assert inventory(owner, 111) == 24 and inventory(owner, 6025030) == 0xffffffff
                assert next(x for x in call(a,"ShopInfo",shop_id=600).grids if x.grid_id==33).buy_times == 2
                fixture_coins(owner, 6025030, 0)
                # Native blind boxes grant one candidate per box. Whole boxes
                # grant every advertised piece, and an invalid choice is free.
                stamp[0] = datetime(2026, 1, 4, 12, tzinfo=stamp[0].tzinfo)
                fixture_coins(owner, 102, 400)
                sold = purchase(a, 108, 500, 18, 2, 6020980)
                assert sold.status == pb.StatusCode_OK, sold
                assert deltas(sold) == {6020980: 2} and inventory(owner, 102) == 0
                assert open_box(a, 109, 6020980, 1, choice=5043607).status == pb.StatusCode_BAD_REQ
                assert inventory(owner, 6020980) == 2
                def choose_id(item):
                    return lambda rows: next(row for row in rows if row["item_i_d"] == item)
                with patch("private_gift_contents.random.choice", side_effect=choose_id(5043608)) as furniture:
                    blind = open_box(a, 110, 6020980, 2)
                    assert blind.status == pb.StatusCode_OK and deltas(blind) == {5043608: 2}
                    assert furniture.call_count == 2
                fixture_coins(owner, 6020990, 1)
                fixed = open_box(a, 111, 6020990, 1)
                assert fixed.status == pb.StatusCode_OK
                assert deltas(fixed) == dict.fromkeys(range(5043607, 5043611), 1)
                fixture_coins(owner, 6000080, 2)
                with patch("private_gift_contents.random.randint", side_effect=(20, 30)) as candy:
                    opened = open_box(a, 112, 6000080, 2)
                    assert opened.status == pb.StatusCode_OK and deltas(opened) == {6007: 50}
                    assert candy.call_count == 2
                fixture_coins(owner, 6010010, 1)
                bundle = open_box(a, 113, 6010010, 1)
                assert bundle.status == pb.StatusCode_OK and deltas(bundle)[191] == 30
                fixture_coins(owner, 6100030, 1)
                assert open_box(a, 114, 6100030, 1, choice=101).status == pb.StatusCode_BAD_REQ
                picked = open_box(a, 115, 6100030, 1, choice=102)
                assert picked.status == pb.StatusCode_OK and deltas(picked) == {102: 100}
                from utils import db
                with game.lock, db.conn:
                    db.conn.execute("DELETE FROM characters WHERE player_id=? AND character_id=?", (owner, 401001))
                fixture_coins(owner, 6000090, 2)
                with patch("private_gift_contents.random.choice", side_effect=choose_id(401001)):
                    first = open_box(a, 116, 6000090, 1)
                    second = open_box(a, 117, 6000090, 1)
                assert first.status == second.status == pb.StatusCode_OK
                assert first.items[0].main_item.is_new
                assert first.items[0].main_item.character.character_id == 401001
                assert not second.items[0].main_item.is_new
                assert [(i.item_id, i.base_item.num) for i in second.items[0].transformed_item] == [(34101, 3)]
                assert inventory(owner, 34101) == 3
                assert open_box(a, 117, 6000090, 1) == second and inventory(owner, 34101) == 3
                fixture_coins(owner, 34101, 0xffffffff)
                fixture_coins(owner, 6000090, 1)
                with patch("private_gift_contents.random.choice", side_effect=choose_id(401001)):
                    overflow = open_box(a, 120, 6000090, 1)
                assert overflow.status == pb.StatusCode_CFG_NOT_FOUND and not overflow.items
                assert inventory(owner, 6000090) == 1 and inventory(owner, 34101) == 0xffffffff
                with game.lock:
                    weapon = first.items[0].main_item.character.equipment_presets[0].weapon
                    starter = pb.ItemDetail.FromString(db.get_item_detail(owner, instance_id=weapon))
                assert starter.main_item.weapon.level == 1
                fixture_coins(owner, 6020330, 2)
                with patch("private_gift_contents.random.choice", side_effect=lambda rows: rows[-1]) as star_box:
                    stars = open_box(a, 118, 6020330, 2)
                    assert stars.status == pb.StatusCode_OK and deltas(stars) == {102: 76}
                    assert star_box.call_count == 2 and len(star_box.call_args.args[0]) == 8
                fixture_coins(owner, 6025000, 1)
                with patch("private_poster_gifts.choice", return_value=11170):
                    wrapper = open_box(a, 119, 6025000, 1)
                assert wrapper.status == pb.StatusCode_OK
                assert [row.main_item.poster.poster_id for row in wrapper.items] == [11170]
                stamp[0] = datetime(2026, 11, 24, 13, tzinfo=stamp[0].tzinfo)
                fixture_coins(owner, 102, 200)
                # Fresh roles already own the basic rod. The same grid still sells
                # a real weapon instance to older inventories missing this tool.
                assert purchase(a,700,15000,1,1).status==pb.StatusCode_SHOP_ITEM_ALREADY_IN_BAG
                from utils import db
                with game.lock,db.conn:
                    for raw in db.get_item_detail(owner,table="items_s"):
                        rod=pb.ItemDetail.FromString(raw).main_item
                        if rod.item_id==1006001:
                            db.del_item_detail(owner,rod.weapon.instance_id)
                gear=purchase(a,71,15000,1,1)
                assert gear.status==pb.StatusCode_OK and gear.items[0].main_item.weapon.instance_id>0,gear
                assert purchase(a,72,15000,1,1).status==pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                remain=inventory(owner,102)
                assert purchase(a,73,500,1,1).status==pb.StatusCode_OK
                assert inventory(owner,102)==remain-150
                assert purchase(a,74,500,1,1).status==pb.StatusCode_ITEM_NOT_ENOUGH
                # Original event window and increasing-price table: base 2, then 4, then 6.
                assert purchase(a,75,19000,1,1).status==pb.StatusCode_MODULE_CLOSE
                stamp[0]=datetime(2025,4,10,12,tzinfo=stamp[0].tzinfo)
                fixture_coins(owner,6019,12)
                for pid,remaining in [(80,10),(81,6),(82,0)]:
                    assert purchase(a,pid,19000,1,1).status==pb.StatusCode_OK
                    assert inventory(owner,6019)==remaining
                assert purchase(a,83,19000,1,1).status==pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                # In-window 70% national costume listing costs 180 * .7 = 126 private stones.
                stamp[0]=datetime(2025,6,12,12,tzinfo=stamp[0].tzinfo)
                fixture_coins(owner,108,200)
                with game.lock,db.conn:
                    db.conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?",(owner,4640181))
                discounted=purchase(a,84,900,14,1)
                assert discounted.status==pb.StatusCode_OK and inventory(owner,108)==74,discounted
                assert discounted.items[0].main_item.WhichOneof("item")=="outfit"
                # The stock client confirms the shortfall before issuing its ordinary purchase request.
                fixture_coins(owner,102,100)
                assert purchase(a,85,500,1,1).status==pb.StatusCode_OK
                assert inventory(owner,102)==0 and inventory(owner,108)==24
            game.stop()
            game.start()
            stamp[0]=datetime(2026,11,24,14,tzinfo=stamp[0].tzinfo)
            a,_=connect(0)
            b,_=connect(1)
            with a,b:
                assert call(a,"ShopInfo",shop_id=11000).grids[0].buy_times==4
                assert call(b,"ShopInfo",shop_id=11000).grids[0].buy_times==0
                with closing(sqlite3.connect(root / "game.sqlite")) as dbc:
                    stored = dbc.execute("SELECT instance_id FROM items_s WHERE player_id=? AND instance_id IN (?,?)",
                                         (owner, *posters)).fetchall()
                assert {value for value, in stored} == set(posters)
                assert next(x for x in call(a,"ShopInfo",shop_id=600).grids if x.grid_id==33).buy_times == 2
                assert purchase(a,90,400,1,1).status==pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
                stamp[0]+=timedelta(days=1)
                assert purchase(a,91,400,1,1).status==pb.StatusCode_OK
    finally:
        game.stop()
    print("PASS native NPC and virtual-currency shops: configured amounts/discounts/price ladders, equipment, free daily box, atomic payments, retry, role isolation and reset/restart.")

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--resources",required=True,type=Path)
    with TemporaryDirectory() as path:
        run(Path(path),p.parse_args().resources)
