"""Settle a realm-issued code and its per-player receipt in the game database transaction."""
from functools import partial
import json

from network.msg_id import MsgId
from private_activity_rewards import deliver_once
from private_dungeons import credit_player_experience
from private_gameplay_transaction import run
from private_shop import now
from proto import net_pb2 as pb
from realm_codes import PERMANENT_CODES, ensure_schema, normalize
from utils import db


def setup():
    ensure_schema(db.conn, attached=True)
    db.conn.execute("CREATE TABLE IF NOT EXISTS pc_redeem_totals(code TEXT PRIMARY KEY, uses INTEGER NOT NULL) WITHOUT ROWID")


def permanent(session, code, pending):
    player = session.player_id
    inserted = db.conn.execute(
        "INSERT OR IGNORE INTO claimed_rewards(player_id,system,key) VALUES(?,'reward_code',?)", (player, code))
    if not inserted.rowcount:
        return pb.StatusCode_REDEMPTION_CODE_USED

    if code == "OFALLITEMS":
        from private_all_items import grant_all_items
        grant_all_items(session, pending)
        title = "全物品兑换完成"
        body = "物品已发到当前角色。宠物仓空间不足时，剩余宠物会寄到邮箱。"
    else:
        from private_completion_profile import complete_profile
        from private_completion_quests import complete_quests
        from private_completion_world import complete_world
        complete_quests(session, pending)
        complete_profile(session, pending)
        complete_world(session, pending)
        title = "永久进度已解锁"
        body = "永久任务、地图探索和成就已补全，对应奖励已标为已领取。全解需同步大量存档数据，游戏可能短暂卡顿，请等待加载完成。重新登录可刷新剧情章节和其余页面。"
    from private_wishes import send_mail
    mid = send_mail(player, title, body, [], now(), None, sender="区服公告")
    mail = pb.MailBriefData.FromString(db.get_mail(player, mid))
    pending.notices.append((MsgId.ReceiveMailNotice, pb.ReceiveMailNotice(status=pb.StatusCode_OK, mail=mail)))
    return pb.StatusCode_OK


def claim(session, req, rsp, pending, *, kind):
    try:
        code = normalize(req.code)
    except ValueError:
        return pb.StatusCode_REDEMPTION_CODE_NOT_EXIST
    row = db.conn.execute("SELECT quota,expiry,rewards FROM authority.realm_reward_codes WHERE code=? AND kind=? AND enabled=1",
                          (code,kind)).fetchone()
    if kind == "redemption" and not row:
        from private_offer_mail import CATEGORIES, issue
        if (code in CATEGORIES or code in PERMANENT_CODES) and not db.conn.execute(
                "SELECT 1 FROM authority.realm_reward_codes WHERE code=?", (code,)).fetchone():
            return permanent(session, code, pending) if code in PERMANENT_CODES else issue(session, code, pending)
    if not row or row[1] and row[1] < now().strftime("%Y-%m-%d %H:%M:%S"):
        return pb.StatusCode_REDEMPTION_CODE_NOT_EXIST
    pid = session.player_id
    if db.conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system='reward_code' AND key=?",
                       (pid,code)).fetchone():
        return pb.StatusCode_REDEMPTION_CODE_USED
    used = db.conn.execute("SELECT uses FROM pc_redeem_totals WHERE code=?", (code,)).fetchone()
    if row[0] and used and used[0]>=row[0]:
        return pb.StatusCode_REDEMPTION_CODE_NUM_IS_MAX
    amounts = {int(k):v for k,v in json.loads(row[2]).items()}
    status = deliver_once(session,"reward_code",code,amounts,rsp.rewards)
    if status != pb.StatusCode_OK:
        return status
    if 1 in amounts:
        pending.notices.append((MsgId.PlayerLevelExpNotice,credit_player_experience(pid,amounts[1])))
    db.conn.execute("""INSERT INTO pc_redeem_totals VALUES(?,1)
                    ON CONFLICT(code) DO UPDATE SET uses=uses+1""",(code,))
    return pb.StatusCode_OK


redeem_claim = partial(claim, kind="redemption")
inherit_claim = partial(claim, kind="inherit")


def redeem(session, req, rsp):
    status = run(session, req, rsp, redeem_claim)
    if status == pb.StatusCode_OK:
        rsp.code = req.code
    return status


def inherit(session, req, rsp):
    status = run(session, req, rsp, inherit_claim)
    rsp.code_str = req.code
    return status
