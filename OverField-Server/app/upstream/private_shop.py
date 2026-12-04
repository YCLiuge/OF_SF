"""PC ShopInfo/ShopBuy share the selected goods, price schedule and per-role purchase counter."""
from collections import Counter
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from google.protobuf.message import DecodeError
from network.msg_id import MsgId
from private_gift_contents import fixed_shop_gift, inventory_gift
from private_ground_loot import equipment_level as roll_equipment_level
from proto import net_pb2 as pb
from utils import db, inventory_index
from utils.pb_create import make_item
from utils.res_loader import res

CN=timezone(timedelta(hours=8))
INSTANCE_TAGS={pb.EBagItemTag_Weapon,pb.EBagItemTag_Armor,pb.EBagItemTag_Poster,pb.EBagItemTag_TreasureMap}
UNSUPPORTED={pb.EBagItemTag_Gift,pb.EBagItemTag_Card,pb.EBagItemTag_Inscription,
             pb.EBagItemTag_Pet,pb.EBagItemTag_MonthlyCard,pb.EBagItemTag_BattlePassCard,
             pb.EBagItemTag_MonthlyGiftCard,pb.EBagItemTag_BattlePassGiftCard,pb.EBagItemTag_MoonCard}


def now():
    return datetime.now(CN)


def in_window(row,instant):
    moment=instant.strftime("%Y-%m-%d %H:%M:%S")
    return row.get("opening_time","")<=moment<= (row.get("closing_time") or "9999")


def counter_key(grid, instant, *, season=None):
    # Legacy 1.1.12 saves use the pool ID and reset period as their purchase key.
    refresh=grid.get("new_shop_refresh_type")
    if refresh==2:
        day=int(instant.replace(hour=0,minute=0,second=0,microsecond=0).timestamp())//86400-(instant.hour<4)
        period=f"d{day}"
    elif refresh==3:
        year,week,_=instant.isocalendar()
        period=f"w{year:04d}-W{week:02d}"
    elif refresh==4:
        period="m"+instant.strftime("%Y%m")
    else:
        period="p"
    key = f"{grid['shop_pool_i_d']}:{period}"
    if season:
        from private_battle_pass import rotation_key
        cycle = rotation_key(season)
        if cycle:
            return f"{key}@{cycle}"
    return key


def count(player,key):
    row=db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='shop_buy' AND k=?",(player,key)).fetchone()
    return int(row[0]) if row else 0


def goods_and_count(player, shop_id, board, grid, level, instant, *, season=None, activity_gift=False):
    key = counter_key(grid, instant, season=season)
    if shop_id != 20600 or grid["shop_pool_i_d"] != 20611:
        goods = select_goods(grid, level, instant, season=season, activity_gift=activity_gift)
        return goods, key, count(player, key)

    pool = res.index("Shop", "pool")[20611]["items"]
    eligible = [row for row in pool
                if row.get("min_level", 1) <= level <= row.get("max_level", 100)
                and in_window(row, instant)]
    siblings = sorted(row["grid_i_d"] for row in board["items"] if row["shop_pool_i_d"] == 20611)
    index = siblings.index(grid["grid_i_d"])
    # Only the first of the old duplicate slots inherits the legacy counter.
    # It keeps the old offer for the remainder of that period.
    legacy = count(player, key)
    selected = eligible[:1] if legacy else []
    alternatives = eligible[len(selected):]
    random.Random(f"{player}:{key}").shuffle(alternatives)
    selected.extend(alternatives)
    slot_key = f"{key}:slot{grid['grid_i_d']}"
    bought = count(player, slot_key) + (legacy if index == 0 else 0)
    return selected[index] if index < len(selected) else None, slot_key, bought


def select_goods(grid, level, instant, *, season=None, pool_id=None, activity_gift=False):
    pool=res.index("Shop","pool").get(pool_id if pool_id is not None else grid["shop_pool_i_d"],{})
    if season:
        # Pass merchandise follows its effective opening. Preserve a relative
        # delay such as the February edition's one-second purchase offset.
        original = res.index("Activity", "activity")[season["i_d"]]
        start = datetime.fromisoformat(original["opening_time"]).replace(tzinfo=CN)
        end = datetime.fromisoformat(original["closing_time"]).replace(tzinfo=CN)
        moved = datetime.fromisoformat(season["opening_time"]).replace(tzinfo=CN)
        instant = min(end, start + (instant - moved))
    # Activity gift merchandise uses the effective window of the verified activity.
    return next((v for v in pool.get("items",()) if (level is None or v.get("min_level",1)<=level<=v.get("max_level",100))
                 and (activity_gift or in_window(v,instant))),None)


def grid_info(view,shop,grid,goods,bought):
    view.id=shop
    view.grid_id=grid["grid_i_d"]
    view.pool_id=grid["shop_pool_i_d"]
    view.pool_index=goods.get("index",1)
    view.buy_times=bought


def info(session,req,rsp):
    rsp.shop_id=req.shop_id
    cfg=res.index("Shop","grid").get(req.shop_id)
    if cfg is None:
        return pb.StatusCode_CFG_NOT_FOUND
    instant=now()
    import private_activity_gift
    from private_battle_pass import shop_season
    from private_events import settings

    gift = private_activity_gift.by_shop().get(req.shop_id)
    template, season = shop_season(req.shop_id, instant)
    if gift:
        if private_activity_gift.open_edition(gift, instant, settings(instant)) is None:
            return pb.StatusCode_OK
    elif (template and not season) or (not template and not in_window(res.index("Shop","info").get(req.shop_id,{}),instant)):
        return pb.StatusCode_OK
    gift_owned = gift is not None and private_activity_gift.mode(session.player_id, gift) is not None
    level=db.get_players_info(session.player_id,"level")[0]
    for grid in cfg.get("items",()):
        goods, _, bought = goods_and_count(session.player_id, req.shop_id, cfg, grid, level, instant,
                                           season=season, activity_gift=gift is not None)
        if goods:
            grid_info(rsp.grids.add(),req.shop_id,grid,goods,max(bought, int(gift_owned)))
    return pb.StatusCode_OK


def quote(goods,bought,quantity):
    charges=Counter()
    for currency in goods.get("shop_currency_item",()):
        if not currency.get("currency_i_d"):
            return None
        unit=currency.get("price",0)
        if bought and currency.get("increasing_i_d"):
            steps=res.index("Shop","increasing").get(currency["increasing_i_d"],{}).get("items",())
            if not steps:
                return None
            unit=steps[min(bought-1,len(steps)-1)]["price"]
        # PC OnBuy checks current unit price * selected quantity * discount, rounded to the nearest integer.
        price=Decimal(unit*quantity)*Decimal(str(goods.get("discount",1)))
        charges[currency["currency_i_d"]]+=int(price.to_integral_value(rounding=ROUND_HALF_UP))
    return charges


def balance(player,item):
    raw=db.get_item_detail(player,item)
    return pb.ItemDetail.FromString(raw) if raw else None


def already_owned(player,item,tag):
    if tag in INSTANCE_TAGS:
        try:
            return inventory_index.contains_template(db.conn, player, item)
        except DecodeError:
            # The legacy lookup can match a template before reaching a malformed row.
            return any(pb.ItemDetail.FromString(raw).main_item.item_id == item
                       for raw in db.get_item_detail(player, table="items_s"))
    detail=balance(player,item)
    return bool(detail and (detail.main_item.WhichOneof("item")!="base_item" or detail.main_item.base_item.num>0))


class UnsupportedGoods(Exception):
    pass


def fixed_gift(player,template,level):
    """National shop gift boxes list world/level-specific reward groups. Only exact unconditional grants qualify."""
    world=db.get_players_info(player,"world_level")[0]
    maps=res.index("Reward","world_level_pool").get(template,{}).get("world_level_pool_group",())
    group_ids=[r["pool_i_d"] for r in maps if r.get("world_level",0)==world]
    group_ids=group_ids or [r["pool_i_d"] for r in maps if not r.get("world_level")]
    result=Counter()
    for group in group_ids or [template]:
        for row in res.index("Reward","reward_pool").get(group,{}).get("reward_pool_group",()):
            source=res.index("Reward","reward_item_pool").get(row["reward_pool_group_i_d"],{})
            choices=[a for a in source.get("reward_item_pool_group",()) if a.get("min_level_limit",0)<=level<=a.get("max_level_limit",0xffffffff)]
            if len(choices)!=1:
                return None
            choice=choices[0]
            if choice.get("need_items") or choice.get("item_min_count",1)!=choice.get("item_max_count",1):
                return None
            result[choice["item_i_d"]]+=choice.get("item_min_count",1)
    return result or None


def award(player,amounts,rsp,notice, *, equipment_level=None, equipment_band=None, gift=False):
    for item,qty in amounts.items():
        tag=res.index("Item","item")[item]["new_bag_item_tag"]
        if gift and tag == pb.EBagItemTag_Card:
            from private_gacha import award as award_character
            from private_gameplay_transaction import Rejected, StackChanges

            balances = StackChanges(player)
            try:
                for _ in range(qty):
                    award_character(player, item, rsp.items.add(), notice,
                                    balances=balances, character_gift=True)
                balances.flush(notice)
            except Rejected as error:
                raise UnsupportedGoods from error
        elif tag in INSTANCE_TAGS:
            for _ in range(qty):
                try:
                    level = roll_equipment_level(item, equipment_band) if equipment_band else equipment_level
                except ValueError as error:
                    raise UnsupportedGoods from error
                instance=make_item(item,1,player,equipment_level=level)
                kind=instance.main_item.WhichOneof("item") if instance else None
                if kind not in ("weapon","armor","poster","treasure"):
                    raise UnsupportedGoods
                db.set_item_detail(player,instance.SerializeToString(),instance_id=getattr(instance.main_item,kind).instance_id)
                rsp.items.add().CopyFrom(instance)
                notice.items.add().CopyFrom(instance)
        else:
            if tag==pb.EBagItemTag_Fashion:
                old=balance(player,item)
                if old and old.main_item.WhichOneof("item")=="outfit":
                    rsp.items.add().CopyFrom(old)
                    continue
            delta=make_item(item,qty,player)
            if not delta or delta.main_item.WhichOneof("item") not in ("base_item","outfit"):
                raise UnsupportedGoods
            rsp.items.add().CopyFrom(delta)
            if delta.main_item.WhichOneof("item")=="base_item":
                old=balance(player,item)
                if old:
                    if old.main_item.WhichOneof("item")!="base_item" or qty+old.main_item.base_item.num>0xffffffff:
                        raise UnsupportedGoods
                    old.main_item.base_item.num+=qty
                    delta=old
            db.set_item_detail(player,delta.SerializeToString(),item)
            notice.items.add().CopyFrom(delta)


def buy(session,req,rsp):
    player=session.player_id
    rsp.shop_id=req.shop_id
    board=res.index("Shop","grid").get(req.shop_id,{})
    grid=next((g for g in board.get("items",()) if g["grid_i_d"]==req.grid_id),None)
    instant=now()
    if not grid:
        return pb.StatusCode_CFG_NOT_FOUND
    if grid.get("goods_i_d") or not in_window(res.index("Shop","info").get(req.shop_id,{}),instant):
        return pb.StatusCode_MODULE_CLOSE
    level=db.get_players_info(player,"level")[0]
    db.reserve_inventory_write()
    goods, key, bought = goods_and_count(player, req.shop_id, board, grid, level, instant)
    if not goods or not goods.get("item_i_d"):
        return pb.StatusCode_CFG_NOT_FOUND
    item=goods["item_i_d"]
    if req.item_id and req.item_id!=item:
        return pb.StatusCode_BAD_REQ
    params={r["key"]:r.get("values",[]) for r in res["GlobalConfig"]["config"]["datas"] if r.get("key") in ("ShopBuy_Item_MaxNum","Shop_Dispatched_ItemIDList")}
    quantity=req.buy_times
    if not 1<=quantity<=int(params["ShopBuy_Item_MaxNum"][0]):
        return pb.StatusCode_SHOP_SINGLE_BUY_NUM_LIMIT
    limit=grid.get("buy_max_count",-1)
    if limit>=0 and bought+quantity>limit or bought+quantity>0xffffffff:
        return pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT
    amounts=Counter({item:goods["item_num"]*quantity})
    if goods.get("add_item_i_d") and goods.get("add_item_num"):
        amounts[goods["add_item_i_d"]]+=goods["add_item_num"]*quantity
    catalog=res.index("Item","item")
    shipped={int(x) for x in params.get("Shop_Dispatched_ItemIDList",())}
    for template,units in list(amounts.items()):
        if catalog.get(template,{}).get("new_bag_item_tag")==pb.EBagItemTag_Gift and not inventory_gift(template):
            contents=fixed_shop_gift(player,template,level)
            if not contents:
                return pb.StatusCode_CFG_NOT_FOUND
            del amounts[template]
            for template_item,per_box in contents.items():
                amounts[template_item]+=units*per_box
    if any(i in shipped or i not in catalog or
           (catalog[i]["new_bag_item_tag"] in UNSUPPORTED and not inventory_gift(i)) for i in amounts):
        return pb.StatusCode_MODULE_CLOSE
    tag=catalog[item]["new_bag_item_tag"]
    if not goods.get("is_repeated_in_bag") or tag==pb.EBagItemTag_Fashion:
        if already_owned(player,item,tag):
            return pb.StatusCode_SHOP_ITEM_ALREADY_IN_BAG
        if quantity>1:
            return pb.StatusCode_SHOP_SINGLE_BUY_NUM_LIMIT
    charges=quote(goods,bought,quantity)
    if charges is None:
        return pb.StatusCode_CFG_NOT_FOUND
    # A finite original limit is required before issuing any free goods.
    if not any(charges.values()) and limit<1:
        return pb.StatusCode_MODULE_CLOSE
    notice=pb.PackNotice(status=pb.StatusCode_OK)
    if 102 in charges:
        stars=balance(player,102)
        available=stars.main_item.base_item.num if stars and stars.main_item.WhichOneof("item")=="base_item" else 0
        missing=max(0,charges[102]-available)
        if missing:
            # The native star-purchase confirmation allows private 108 stones to cover a 102 shortfall.
            charges[108]+=missing
            charges[102]-=missing
    payments={}
    for currency,price in charges.items():
        if price<=0:
            continue
        purse=balance(player,currency)
        if not purse or purse.main_item.WhichOneof("item")!="base_item" or purse.main_item.base_item.num<price:
            return pb.StatusCode_ITEM_NOT_ENOUGH
        purse.main_item.base_item.num-=price
        payments[currency]=purse
    db.conn.execute("SAVEPOINT pc_shop_sale")
    try:
        for currency,purse in payments.items():
            db.set_item_detail(player,purse.SerializeToString(),currency)
            notice.items.add().CopyFrom(purse)
        award(player,amounts,rsp,notice)
        db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'shop_buy',?,?)",(player,key,count(player,key)+quantity))
    except UnsupportedGoods:
        db.conn.execute("ROLLBACK TO pc_shop_sale")
        del rsp.items[:]
        return pb.StatusCode_CFG_NOT_FOUND
    except BaseException:
        db.conn.execute("ROLLBACK TO pc_shop_sale")
        raise
    finally:
        db.conn.execute("RELEASE pc_shop_sale")
    grid_info(rsp.grids,req.shop_id,grid,goods,bought+quantity)
    session.send(MsgId.PackNotice,notice,0)
    return pb.StatusCode_OK
