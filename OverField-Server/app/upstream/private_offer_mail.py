"""Offer this realm's free goods through the retail mailbox when checkout buttons are disabled."""
from network.msg_id import MsgId
from proto import net_pb2 as pb
from utils import db
from utils.res_loader import res
import private_gifts
import private_shop as shop
from private_wishes import send_mail

CATEGORIES = {"OFMONTH": 200, "OFGEMS": 100, "OFSALE": 300, "OFPASS": None}
SENDER = "区服免费商店"
HELP = ("区服免费商店：打开设置中的兑换码，输入 OFMONTH（月卡）、OFGEMS（菱石）、"
        "OFSALE（打折优惠）或 OFPASS（当期通行证）。打开游戏邮箱，选中商品后点「领取」。"
        "「一键领取」会领取邮箱内全部可领附件。")


def describe_once(session, board):
    if getattr(session, "offer_help_sent", False):
        return
    if board not in (100, 200, 300) and not any(
            template.get("shop_i_d") == board for template in res.index("BattlePass", "battle_pass").values()):
        return
    from private_request import set_after_commit
    row = db.conn.execute("INSERT OR IGNORE INTO player_kv VALUES(?,'mail_delivery','free_store_help',1)",
                          (session.player_id,))
    if row.rowcount:
        send_mail(session.player_id, "免费商店领取指南", HELP, [], shop.now(), session, sender=SENDER)
    set_after_commit(session, "offer_help_sent", True)


def pass_shops(instant):
    from private_battle_pass import _template, active_seasons
    return {_template(row)["shop_i_d"]: row for row in active_seasons(instant)}


def expired(mail, instant):
    return mail.overdue_day and instant.timestamp() >= mail.send_time + mail.overdue_day * 86400


def issue(session, code, pending):
    player = session.player_id
    instant = shop.now()
    from private_battle_pass import rotation_key
    boards = {CATEGORIES[code]: None} if CATEGORIES[code] is not None else pass_shops(instant)
    level = db.get_players_info(player, "level")[0]
    available = 0
    for entry in private_gifts.catalog():
        board, grid_id = entry["shop"], entry["grid"]
        if board not in boards:
            continue
        season = boards[board]
        grid = next(g for g in res.index("Shop", "grid")[board]["items"] if g["grid_i_d"] == grid_id)
        bought = shop.count(player, shop.counter_key(grid, instant, season=season))
        limit = grid.get("buy_max_count", -1)
        if limit >= 0 and bought >= limit:
            continue
        pool = grid.get("first_buy_shop_pool_i_d", entry["pool"]) if not bought else entry["pool"]
        goods = (shop.select_goods(grid, level, instant, season=season, pool_id=pool) if season else
                 next((r for r in res.index("Shop", "pool")[pool]["items"]
                       if r.get("min_level", 1) <= level <= r.get("max_level", 100)), None))
        if not goods or not goods.get("item_i_d") or not goods.get("item_num"):
            continue
        available += 1
        key = f"{board}/{grid_id}"
        if cycle := rotation_key(season):
            key += "/" + cycle
        row = db.conn.execute("SELECT v FROM player_kv WHERE player_id=? AND ns='offer_mail' AND k=?",
                              (player, key)).fetchone()
        raw = db.get_mail(player, int(row[0])) if row else None
        if raw:
            prior = pb.MailBriefData.FromString(raw)
            if prior.mail_state != pb.MailState_CLAIMED:
                if not expired(prior, instant):
                    continue
                # A collected expired letter can still appear in the inbox. Retire its preview before replacing it.
                prior.mail_state = pb.MailState_CLAIMED
                db.set_mail(player, prior.mail_id, prior.SerializeToString())
        title = entry["title"]
        if board == 200:
            title = "月卡 · 30天"
        elif code == "OFPASS":
            title = "高级通行证 " + season["opening_time"][:10]
        preview = [(goods["item_i_d"], goods["item_num"])]
        text = "点「领取」即可免费获得本服商品。" + ("月卡日奖请在月卡页领取。" if board == 200 else
                "首领加赠按领取时的角色记录结算。" if board == 100 else "")
        mid = send_mail(player, title, text, preview, instant, None, sender=SENDER)
        db.conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'offer_mail',?,?)", (player, key, mid))
        message = pb.MailBriefData.FromString(db.get_mail(player, mid))
        pending.notices.append((MsgId.ReceiveMailNotice, pb.ReceiveMailNotice(status=pb.StatusCode_OK, mail=message)))
    if not available:
        return pb.StatusCode_SHOP_GRID_BUY_NUM_LIMIT if boards else pb.StatusCode_Activity_Close
    return pb.StatusCode_OK


def selections(player, mails):
    if not any(mail.sender == SENDER for mail in mails):
        return {}
    return {int(mid): key.split("/") for key, mid in db.conn.execute(
        "SELECT k,v FROM player_kv WHERE player_id=? AND ns='offer_mail'", (player,))}


def settle(player, mail, product):
    shop_id, grid_id = map(int, product[:2])
    instant = shop.now()
    if expired(mail, instant):
        return pb.StatusCode_MAIL_NO_REWARD, None, None, []
    if shop_id not in (100, 200, 300):
        from private_battle_pass import rotation_key
        active = pass_shops(instant).get(shop_id)
        if not active or rotation_key(active) != (product[2] if len(product) > 2 else ""):
            return pb.StatusCode_Activity_Close, None, None, []
    return private_gifts.claim(player, shop_id, grid_id, f"realm-offer-mail-{mail.mail_id:010d}")
