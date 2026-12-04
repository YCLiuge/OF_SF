"""Recover an old private inventory and deliver one of every supported item as native packets."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from local_game_service import LocalGameService, MsgId, pb
from local_game_wire import MAX_BODY
from local_identity import LocalIdentity
from private_all_items import grant_all_items
from private_entitlements import FURNITURE_COPIES, FURNITURE_VERSION, INVENTORY_VERSION, grant
from private_gameplay_transaction import GameplayWrite
from private_warehouse import inventory_notices
from test_game_realm import login, join
from test_login_inventory import ready_inventory
from utils import db
from utils.pb_create import make_item


def run(state, resources):
    identity = LocalIdentity(state / "identity.sqlite3")
    user = identity.create_profile("背包回归")
    game = LocalGameService(identity, state, resources, port=0)
    game.start()
    try:
        sock, _, pid = login(game.port, identity.issue_ticket(*user))
        with sock:
            join(sock)
            with game.lock, db.conn:
                session = game.active[user[0]]
                conn = db.conn
                templates = session.entitlements
                stock, = (packet for packet in inventory_notices(pid)
                          if packet.items[0].main_item.item_tag == pb.EBagItemTag_Furniture)
                assert {entry.main_item.item_id for entry in stock.items} == templates.furniture
                assert all(entry.main_item.base_item.num == FURNITURE_COPIES for entry in stock.items)
                assert stock.ByteSize() < MAX_BODY
                free, used, orphan = sorted(templates.furniture)[:3]
                conn.execute("DELETE FROM items WHERE player_id=? AND item_id IN (?,?,101,1501)", (pid, free, used))
                placed = pb.FurnitureDetailsInfo(furniture_id=181818, furniture_item_id=used)
                conn.execute("INSERT INTO furnitures VALUES(?,?,?,?,?)", (9999,pid,pid,181818,placed.SerializeToString()))
                placed.furniture_id = 181819
                conn.execute("INSERT INTO furnitures VALUES(?,?,?,?,?)", (9999,pid,pid,181819,placed.SerializeToString()))
                conn.execute("INSERT INTO realm_hand_furniture VALUES(?,?,?)", (pid,181820,used))
                for key in (102, 1502, orphan):
                    db.set_item_detail(pid, make_item(key, 0, pid).SerializeToString(), key)
                letter = pb.MailBriefData(mail_id=1000, mail_state=pb.MailState_CLAIMED, sender="区服公告", title="公益公告")
                for key in (1501, 1502):
                    letter.items.add(item_id=key, num=1_000_000)
                db.set_mail(pid, 1000, letter.SerializeToString())
                conn.execute("DELETE FROM claimed_rewards WHERE player_id=? AND key IN (?,?)",
                             (pid, INVENTORY_VERSION, FURNITURE_VERSION))
                assert grant(conn, pid, templates)
                def amount(key):
                    raw = db.get_item_detail(pid, key)
                    return pb.ItemDetail.FromString(raw).main_item.base_item.num if raw else None
                assert (amount(free), amount(used), amount(101), amount(102), amount(1501), amount(1502)) == (
                    FURNITURE_COPIES, FURNITURE_COPIES-3, 1_000_000, 0, 1_000_000, 0)
                assert amount(orphan) == FURNITURE_COPIES
                db.set_item_detail(pid, make_item(orphan, 12, pid).SerializeToString(), orphan)
                assert not grant(conn, pid, templates) and amount(orphan) == 12
                prior_fashion = db.get_item_detail(pid, min(templates.fashion))
                conn.execute("SAVEPOINT dry_run")
                change = GameplayWrite(pid)
                count = grant_all_items(session, change)
                assert count > 4000 and len(change.notices) > 10
                assert all(mid == MsgId.PackNotice and len(packet.items) <= 256 for mid, packet in change.notices)
                items = {detail.main_item.item_id: detail.main_item for _, packet in change.notices for detail in packet.items}
                assert items[free].base_item.num == FURNITURE_COPIES+1 and items[used].base_item.num == FURNITURE_COPIES-2
                assert items[102].base_item.num == 1 and items[1502].base_item.num == 1
                assert items[20001].inscription.level == 1 and items[200001001].pet.instance_id
                assert items[1000001].weapon.instance_id and items[2111001].armor.instance_id and items[10010].poster.instance_id
                assert items[5070001].treasure.gather_point_index >= 0 and items[5070001].treasure.life_gather_point_index > 0
                assert all(i not in items for i in (1, 10, 110000001, 10199001))
                assert db.get_item_detail(pid, min(templates.fashion)) == prior_fashion
                conn.execute("ROLLBACK TO dry_run")
                conn.execute("RELEASE dry_run")
                assert amount(free) == FURNITURE_COPIES and amount(102) == 0 and not db.get_item_detail(pid, 20001)
                # Occupied pet slots must not make the whole code unusable. Overflow
                # is a durable, normally claimable letter even after disconnected delivery.
                from private_pets import capacity
                from private_mail import claim
                for _ in range(capacity(pid)):
                    pet = make_item(200001001, 1, pid)
                    db.set_item_detail(pid, pet.SerializeToString(), instance_id=pet.main_item.pet.instance_id)
                delivery = GameplayWrite(pid)
                grant_all_items(session, delivery)
                mid, notice = delivery.notices[-1]
                assert mid == MsgId.ReceiveMailNotice and len(notice.mail.items) == 72
                mail = pb.MailBriefData.FromString(db.get_mail(pid, notice.mail.mail_id))
                assert not mail.overdue_day and mail == notice.mail
                result = pb.OperateMailsRsp(operate_type=pb.MailOperateType_CLAIM)
                assert not claim(pid, [mail], result) and result.status == pb.StatusCode_PET_GRID_FULL
                conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'pet_bag','capacity',200)", (pid,))
                result = pb.OperateMailsRsp(operate_type=pb.MailOperateType_CLAIM, status=pb.StatusCode_OK)
                assert claim(pid, [mail], result) and result.status == pb.StatusCode_OK
                assert len({item.main_item.pet.item_id for item in result.claim_result}) == 72
                conn.execute("DELETE FROM realm_hand_furniture WHERE player=?", (pid,))
                conn.execute("DELETE FROM items WHERE player_id=? AND item_id=?", (pid, used))
                wallet = {key: amount(key) for key in (101, 102, 103)}
        with game.slot_available:
            assert game.slot_available.wait_for(lambda: not game.active, timeout=3)
        # Discard the whole initial snapshot, as a late-subscribing inventory screen would.
        # Recover a lost stack while preserving both placements and every other saved quantity.
        sock, _, _ = login(game.port, identity.issue_ticket(*user))
        with sock:
            main, _ = join(sock)
            assert {i.item_id:i.num for i in main.furniture_item_info}[used] == 2
            unlocked, ready = ready_inventory(sock, 290)
            visible = [pb.ItemDetail.FromString(blob).main_item for blob in ready]
            assert unlocked and len(visible) >= 7000
            assert {i.item_id:i.base_item.num for i in visible if i.item_id in wallet} == wallet
            counts = {i.item_id:i.base_item.num for i in visible if i.item_tag == pb.EBagItemTag_Furniture}
            assert len(counts) == 732 and counts[used] == FURNITURE_COPIES
            assert 5046021 in counts and 5046031 not in counts
            assert counts[free] == FURNITURE_COPIES+1 and counts[orphan] == 13
            assert ready_inventory(sock, 300) == (False, [])
    finally:
        game.stop()
    print(f"PASS {len(stock.items)} furniture stacks in {stock.ByteSize()} wire bytes, old inventory holes, "
          "placed copies, spent stacks, native bulk warehouse grant and rollback")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        run(Path(directory), args.resources)
