"""Compare a full national inventory redemption with the original server under the same fixtures."""
from collections import Counter
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from rust_native_tls import connection


def exercise(legacy,player,dsn,pb):
    from local_identity import LocalIdentity
    from local_game_service import LocalGameService
    from test_game_realm import login,join
    from test_native_gacha import call
    from test_native_permanent_codes import redeem
    def inspect(details):
        items={}
        for raw in details:
            data=pb.ItemDetail.FromString(raw).main_item
            key=(data.WhichOneof("item"),data.item_id)
            if key[0]=="base_item":items[key]=data.base_item.num
            else:items[key]=items.get(key,0)+1
        return Counter(items)
    def live_items():
        with connection(dsn) as query:
            return inspect(bytes.fromhex(v) for v in query(f"SELECT encode(payload,'hex') FROM of_native_econ_inventory WHERE uid={player.player_id}"))
    def trigger(sock):
        sock.settimeout(45)
        result,notices=redeem(sock,"OFALLITEMS",4501)
        assert result.status==1,result
        assert redeem(sock,"OFALLITEMS",4501)[0]==result
        assert redeem(sock,"OFALLITEMS",4502)[0].status==891
        return call(sock,"GetMails",4503).mails
    with TemporaryDirectory(prefix="old-full-warehouse-") as root:
        root=Path(root);identity=LocalIdentity(root/"identity.sqlite3")
        game=LocalGameService(identity,root,legacy/"resources",port=0)
        game.start()
        try:
            slot,key=identity.create_profile("物品参照")
            sock,_,uid=login(game.port,identity.issue_ticket(slot,key))
            with closing(sock):
                join(sock)
                with closing(sqlite3.connect(root/"game.sqlite")) as db:
                    def old_items():
                        return inspect(raw for raw, in db.execute("SELECT item_detail_blob FROM items WHERE player_id=? UNION ALL SELECT item_detail_blob FROM items_s WHERE player_id=?",(uid,uid)))
                    before=old_items();mail=trigger(sock);expected=old_items()-before
        finally:
            game.stop()
    before=live_items();actual_mail=trigger(player.stream);actual=live_items()-before
    assert actual==expected,("old/new inventory delta",len(expected),len(actual),dict((expected-actual).most_common(8)),dict((actual-expected).most_common(8)))
    def bound(letters):
        return {m.title:tuple((a.item_id,a.num) for a in m.items) for m in letters if m.title.startswith("全物品兑换")}
    assert bound(actual_mail)==bound(mail)
    print("PASS OFALLITEMS: original and Rust durable stack balances and per-template typed instance deltas match across",len(expected),"changed type/template pairs, replay/mails and pet overflow match")
