"""Grant catalogued virtual gifts in the selected private realm. No merchant or billing integration."""
from collections import Counter
from datetime import timedelta
import re
from secrets import choice, randbelow
from uuid import uuid4

from network.msg_id import MsgId
from private_gift_contents import BOSS_RUSH_BAGS, fixed_shop_gift, gift_amounts, reward_candidates
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res
import private_shop as shop


def catalog():
    import private_activity_gift
    from private_battle_pass import active_seasons, _template
    from private_events import settings

    labels = res["PrivateGiftLabels"]
    instant = shop.now()
    overrides = settings(instant)
    closed = {shop_id for shop_id, gift in private_activity_gift.by_shop().items()
              if private_activity_gift.open_edition(gift, instant, overrides) is None}
    passes = {row["shop_i_d"] for row in res.index("BattlePass", "battle_pass").values()}
    seasons = {}
    for season in active_seasons(instant, overrides=overrides):
        shop_id = _template(season)["shop_i_d"]
        if shop_id in seasons:
            closed.add(shop_id)
        seasons[shop_id] = season
    closed.update(passes - seasons.keys())

    def available(shop_id, grid):
        return (grid.get("goods_i_d") and shop_id not in closed
                and (shop_id not in passes or shop.select_goods(grid, None, instant, season=seasons[shop_id])))

    return [{"shop": board["i_d"], "grid": grid["grid_i_d"], "pool": grid["shop_pool_i_d"],
             "section": labels["sections"][str(board["i_d"])],
             "title": labels["titles"][str(grid["shop_pool_i_d"])]}
            for board in res["Shop"]["grid"]["datas"] for grid in board.get("items", ())
            if available(board["i_d"], grid)]


def setup():
    db.conn.execute("""CREATE TABLE IF NOT EXISTS private_gift_claims(
        player INTEGER NOT NULL REFERENCES players(player_id) ON DELETE CASCADE,
        request TEXT NOT NULL, shop INTEGER NOT NULL, grid INTEGER NOT NULL,
        result BLOB NOT NULL, PRIMARY KEY(player,request)) WITHOUT ROWID""")


def request_key(session, packet_id):
    if not hasattr(session, "gift_session"):
        session.gift_session = uuid4().hex
    return f"{session.gift_session}-{packet_id}" if packet_id else uuid4().hex


_BOSS_RUSH_MODULE_POOL = 6022050
# Retail text promises a very high chance of orange, but client tables contain
# the same number of candidates in each rarity and do not publish server odds.
_BOSS_RUSH_ORANGE_PERCENT = 90


def _boss_rush_modules(level, world, quantity):
    groups = reward_candidates(_BOSS_RUSH_MODULE_POOL, level, world)
    if not groups or len(groups) != 1:
        return None
    items = res.index("Item", "item")
    armors = res.index("Armor", "armor")
    rare, orange = [], []
    for row in groups[0]:
        item_id = row["item_i_d"]
        item = items.get(item_id, {})
        quality = item.get("quality")
        if (row.get("need_items") or row.get("item_min_count") != 1 or row.get("item_max_count") != 1
                or item.get("new_bag_item_tag") != pb.EBagItemTag_Armor or item_id not in armors
                or quality not in (3, 4)):
            return None
        (orange if quality == 4 else rare).append(item_id)
    if not rare or not orange:
        return None
    return Counter(choice(orange if randbelow(100) < _BOSS_RUSH_ORANGE_PERCENT else rare)
                   for _ in range(quantity))


def open_box(session, req, reply):
    player=session.player_id
    if not 1<=req.num<=999:
        return pb.StatusCode_BAD_REQ
    stock=shop.balance(player,req.item_id)
    if not stock or stock.main_item.WhichOneof("item")!="base_item" or stock.main_item.base_item.num<req.num:
        return pb.StatusCode_ITEM_NOT_ENOUGH
    level, world = db.get_players_info(player, "level,world_level")
    equipment_level = None
    if req.item_id in BOSS_RUSH_BAGS:
        template = res.index("GiftBag", "gift_bag").get(req.item_id, {})
        if req.choose_item_id or not template or level < template.get("player_lv", 1):
            return pb.StatusCode_BAD_REQ
        # Both retail item descriptions promise a module. Accept the inner
        # item to cover copies issued by earlier private servers.
        amounts = _boss_rush_modules(level, world, req.num)
        if not amounts:
            return pb.StatusCode_CFG_NOT_FOUND
        equipment_level = level
    else:
        amounts = gift_amounts(player, req.item_id, level, req.num, req.choose_item_id)
        if not amounts:
            return pb.StatusCode_BAD_REQ
    if not db.conn.in_transaction:
        db.conn.execute("BEGIN")
    db.conn.execute("SAVEPOINT private_open_gift")
    notice=pb.PackNotice(status=pb.StatusCode_OK)
    try:
        stock.main_item.base_item.num-=req.num
        db.set_item_detail(player,stock.SerializeToString(),req.item_id)
        notice.items.add().CopyFrom(stock)
        shop.award(player, amounts, reply, notice, equipment_level=equipment_level, gift=True)
    except (shop.UnsupportedGoods,OverflowError):
        db.conn.execute("ROLLBACK TO private_open_gift")
        del reply.items[:]
        return pb.StatusCode_CFG_NOT_FOUND
    except BaseException:
        db.conn.execute("ROLLBACK TO private_open_gift")
        raise
    finally:
        db.conn.execute("RELEASE private_open_gift")
    session.send(MsgId.PackNotice,notice,0)
    return pb.StatusCode_OK


def claim(player, shop_id, grid_id, request_id, *, pool=0):
    """Caller holds the game lock and commits before sending returned game notices."""
    delivery = pb.PaySendGoodsNotice(shop_id=shop_id)
    pack = pb.PackNotice(status=pb.StatusCode_OK)
    def failure(status):
        return status, pb.PaySendGoodsNotice(), pb.PackNotice(), []
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,100}", request_id):
        return failure(pb.StatusCode_BAD_REQ)
    setup()
    old = db.conn.execute("SELECT shop,grid,result FROM private_gift_claims WHERE player=? AND request=?",
                          (player,request_id)).fetchone()
    if old:
        if old[:2] != (shop_id,grid_id):
            return failure(pb.StatusCode_BAD_REQ)
        delivery.ParseFromString(old[2])
        return pb.StatusCode_OK, delivery, pack, []
    board = res.index("Shop","grid").get(shop_id,{})
    grid = next((g for g in board.get("items",()) if g["grid_i_d"]==grid_id and g.get("goods_i_d")),None)
    if not grid or pool not in (0,grid["shop_pool_i_d"],grid.get("first_buy_shop_pool_i_d")):
        return failure(pb.StatusCode_CFG_NOT_FOUND)
    row = db.conn.execute("SELECT level FROM players WHERE player_id=?", (player,)).fetchone()
    if not row:
        return failure(pb.StatusCode_BAD_REQ)
    level = row[0]
    instant = shop.now()
    import private_activity_gift
    activity = private_activity_gift.by_shop().get(shop_id)
    opened_gift = None
    if activity:
        if private_activity_gift.mode(player, activity) is not None:
            return failure(pb.StatusCode_ActivityGift_HasBuy)
        opened_gift = private_activity_gift.open_edition(activity, instant)
        if opened_gift is None:
            return failure(pb.StatusCode_Activity_Close)
    from private_battle_pass import LEVEL_GATED_PURCHASE, _level, _read, payment_key, season_key, shop_season
    battle_pass, season = shop_season(shop_id, instant)
    if battle_pass and season is None:
        return failure(pb.StatusCode_Activity_Close)
    key = shop.counter_key(grid, instant, season=season)
    bought = shop.count(player,key)
    limit = grid.get("buy_max_count", -1)
    if limit >= 0 and bought >= limit:
        return failure(pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT)
    selected = grid.get("first_buy_shop_pool_i_d",grid["shop_pool_i_d"]) if not bought else grid["shop_pool_i_d"]
    if season or opened_gift:
        goods = shop.select_goods(grid, level, instant, season=season, pool_id=selected,
                                 activity_gift=opened_gift is not None)
        if not goods:
            return failure(pb.StatusCode_Activity_Close)
    else:
        # Ordinary archived private gift offers keep their original contents.
        alternatives = [entry for entry in res.index("Shop", "pool")[selected]["items"]
                        if entry.get("min_level", 1) <= level <= entry.get("max_level", 100)]
        if not alternatives:
            return failure(pb.StatusCode_CFG_NOT_FOUND)
        goods = next((entry for entry in alternatives if shop.in_window(entry, instant)), alternatives[-1])
    totals = Counter()
    for item,num in ((goods.get("item_i_d"),goods.get("item_num",0)),
                     (goods.get("add_item_i_d"),goods.get("add_item_num",0))):
        if item and num:
            totals[item]+=num
    extra = []
    if activity:
        extra.append((MsgId.ActivityGiftBuyNotice, pb.ActivityGiftBuyNotice(
            status=pb.StatusCode_OK, activity_gift_id=activity["i_d"])))
    if battle_pass:
        # An activated or previously purchased track already belongs to this player.
        pass_key = payment_key(season, battle_pass)
        if _read(player, "pass_card", season_key(season)) or _read(player, "private_pass", pass_key):
            return failure(pb.StatusCode_BattlePass_HasBuy)
    if not totals and not activity:
        return failure(pb.StatusCode_CFG_NOT_FOUND)
    item_table = res.index("Item","item")
    for item, quantity in totals.copy().items():
        if item_table.get(item,{}).get("new_bag_item_tag")==pb.EBagItemTag_Gift:
            contents=fixed_shop_gift(player,item,level)
            if contents:
                del totals[item]
                for part,units in contents.items():
                    totals[part]+=units*quantity
    if any(i not in item_table or n<=0 for i,n in totals.items()):
        return failure(pb.StatusCode_CFG_NOT_FOUND)
    # BEGIN keeps releasing the nested savepoint from committing an enclosing HTTP/game operation.
    if not db.conn.in_transaction:
        db.conn.execute("BEGIN")
    db.conn.execute("SAVEPOINT private_gift")
    try:
        for item,qty in totals.items():
            if item_table[item]["new_bag_item_tag"]==pb.EBagItemTag_Fashion and shop.already_owned(player,item,pb.EBagItemTag_Fashion):
                delivery.items.add().CopyFrom(shop.balance(player,item))
                continue
            shop.award(player,{item:qty},delivery,pack)
        if activity:
            db.conn.execute("INSERT INTO private_activity_gift_modes VALUES(?,?,1)",
                            (player, activity["i_d"]))
            extra.append((MsgId.ActivityGiftDataNotice,
                          private_activity_gift.notice(player, [opened_gift], instant)))
        if shop_id==200:
            timestamp=int(instant.timestamp())
            current=db.get_month_card_over_due_time(player) or 0
            expiry=min(max(timestamp,current)+30*86400,timestamp+180*86400)
            db.conn.execute("""INSERT INTO month_card(player_id,over_due_time) VALUES(?,?)
                ON CONFLICT(player_id) DO UPDATE SET over_due_time=excluded.over_due_time""",(player,expiry))
            extra.append((MsgId.MonthCardNotice,pb.MonthCardNotice(status=pb.StatusCode_OK,over_due_time=expiry)))
        if battle_pass:
            db.conn.execute("INSERT INTO player_kv VALUES(?,'private_pass',?,?)",
                            (player, pass_key, LEVEL_GATED_PURCHASE))
            total_exp = _read(player, "pass_xp", season_key(season))
            pass_level, current_exp = _level(battle_pass, total_exp)
            extra.append((MsgId.ActivityBattlePassBuyNotice, pb.ActivityBattlePassBuyNotice(
                status=pb.StatusCode_OK, activity_battle_pass_id=battle_pass["i_d"], battle_pass_lv=pass_level,
                total_exp=total_exp, current_exp=current_exp)))
        db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'shop_buy',?,?)",(player,key,bought+1))
        delivery.status=pb.StatusCode_OK
        import private_koi
        private_koi.virtual_purchase(player,instant,goods,delivery,pack,extra)
        shop.grid_info(delivery.grids,shop_id,grid,goods,bought+1)
        delivery.grids.pool_id=selected
        db.conn.execute("INSERT INTO private_gift_claims VALUES(?,?,?,?,?)",
                        (player,request_id,shop_id,grid_id,delivery.SerializeToString()))
    except (shop.UnsupportedGoods, OverflowError):
        db.conn.execute("ROLLBACK TO private_gift")
        return failure(pb.StatusCode_CFG_NOT_FOUND)
    except BaseException:
        db.conn.execute("ROLLBACK TO private_gift")
        raise
    finally:
        db.conn.execute("RELEASE private_gift")
    return pb.StatusCode_OK, delivery, pack, extra


def month_reward(session, reply):
    player=session.player_id
    now=shop.now()
    if (db.get_month_card_over_due_time(player) or 0)<=int(now.timestamp()):
        return pb.StatusCode_FAIL
    key=(now-timedelta(hours=4)).date().isoformat()
    days=db.get_month_card_reward_days(player) or 0
    reply.month_card_reward_days=days
    fresh=db.conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,'private_month_day',?,1)",(player,key)).rowcount
    if not fresh:
        return pb.StatusCode_MOON_CARD_DAYS_LIMIT
    config=next(r for r in res["GlobalConfig"]["config"]["datas"] if r["key"]=="MoonCard_Rveryday_Currency")
    item,qty=map(int,config["values"][0].split(":"))
    notice=pb.PackNotice(status=pb.StatusCode_OK)
    shop.award(player,{item:qty},pb.PaySendGoodsNotice(),notice)
    reply.month_card_reward_days=days+1
    db.set_month_card_reward_days(player,days+1)
    session.send(MsgId.PackNotice,notice,0)
    return pb.StatusCode_OK
