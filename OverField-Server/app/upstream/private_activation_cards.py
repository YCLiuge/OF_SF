"""Apply the two national PC subscription cards through the native bag transaction."""
from datetime import timedelta

from network.msg_id import MsgId
from proto import net_pb2 as pb
import private_battle_pass as passes
import private_events
from private_gameplay_transaction import run
import private_shop as shop
from utils import db
from utils.res_loader import res


def _activate(session, req, rsp, pending):
    if req.choose_item_id or not req.num:
        return pb.StatusCode_BAD_REQ
    player = session.player_id
    instant = shop.now()
    if req.item_id == 127:
        stamp = int(instant.timestamp())
        limit = next(row for row in res["GlobalConfig"]["config"]["datas"] if row.get("key") == "MoonCard_MaxRemainingDay")
        old = db.get_month_card_over_due_time(player) or 0
        expiry = max(stamp, old) + req.num * 30 * 86400
        if expiry > stamp + int(limit["values"][0]) * 86400:
            return pb.StatusCode_MOON_CARD_DAYS_LIMIT
        pending.balances.change(req.item_id, -req.num)
        db.conn.execute("""INSERT INTO month_card(player_id,over_due_time) VALUES(?,?)
            ON CONFLICT(player_id) DO UPDATE SET over_due_time=excluded.over_due_time""", (player, expiry))
        day = (instant - timedelta(hours=4)).date().isoformat()
        claimed = db.conn.execute("SELECT 1 FROM player_kv WHERE player_id=? AND ns='private_month_day' AND k=?",
                                  (player, day)).fetchone()
        pending.notices.append((MsgId.MonthCardNotice, pb.MonthCardNotice(
            status=pb.StatusCode_OK, over_due_time=expiry, is_reward_today=bool(claimed))))
        return pb.StatusCode_OK

    if req.item_id != 128 or req.num != 1:
        return pb.StatusCode_BAD_REQ
    overrides = private_events.settings(instant)
    active = [opened for row in res.index("Activity","activity").values()
              if row.get("new_activity_type") == 3 and (opened := private_events.current(row, instant, overrides))]
    if len(active) != 1:
        return pb.StatusCode_Activity_Close
    row = active[0]
    template = passes._template(row)
    if not template:
        return pb.StatusCode_CFG_NOT_FOUND
    if passes._read(player, "private_pass", template["i_d"]) or passes._read(player, "pass_card", row["i_d"]):
        return pb.StatusCode_BattlePass_HasBuy
    pending.balances.change(req.item_id, -1)
    passes._write(player, "pass_card", row["i_d"], 1)
    notice = pb.ActivityBattlePassInfoNotice(status=pb.StatusCode_OK)
    passes._pass_info(session, notice, row, template, instant)
    info = notice.info[0]
    pending.notices.append((MsgId.ActivityBattlePassBuyNotice, pb.ActivityBattlePassBuyNotice(
        status=pb.StatusCode_OK, activity_battle_pass_id=template["i_d"], battle_pass_lv=info.level,
        total_exp=info.total_exp, current_exp=info.current_exp)))
    pending.notices.append((MsgId.ActivityBattlePassInfoNotice, notice))
    return pb.StatusCode_OK


def activate(session, req, rsp):
    return run(session, req, rsp, _activate)
