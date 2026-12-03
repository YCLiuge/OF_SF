"""Native ownership history, moon rewards and scene-specific emotion interactions."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
from local_game_service import LocalGameService,pb
from local_identity import LocalIdentity
from test_game_realm import join,login
from test_native_gacha import call
from utils import db
from utils.pb_create import make_item
from private_collection_queries import moon_scene
from utils.res_loader import res


def check_instance_history(realm, sock, player):
    from utils.inventory_index import page

    def item(identifier, *, empty=False):
        detail = pb.ItemDetail()
        detail.main_item.item_id = identifier
        if empty:
            detail.main_item.base_item.num = 0
        else:
            detail.main_item.weapon.weapon_id = identifier
            detail.main_item.weapon.instance_id = identifier
        return detail.SerializeToString()

    old, new, spent, another = 509901, 509902, 509903, 509904
    with realm.lock, db.conn:
        db.conn.executemany("INSERT INTO items_s VALUES(?,?,?)",
                            ((player, old, item(old)), (player, spent, item(spent, empty=True))))
        page(db.conn, player, "weapon", None, 0, 0)
        db.conn.execute("UPDATE items_s SET item_detail_blob=? WHERE player_id=? AND instance_id=?",
                        (item(new), player, old))
        db.conn.execute("INSERT INTO items_s VALUES(?,?,?)", (player, another, item(another)))
    owned = set(call(sock, "GetCollectItemIds", 41).item_ids)
    assert {new, another} <= owned and not {old, spent} & owned
    with realm.lock, db.conn:
        page(db.conn, player, "weapon", None, 0, 0)
    assert set(call(sock, "GetCollectItemIds", 42).item_ids) == owned


def run(root,resources):
    ident=LocalIdentity(root/"identity.sqlite3")
    realm=LocalGameService(ident,root,resources,port=0)
    realm.start()
    def connect(profile):
        s,_,p=login(realm.port,ident.issue_ticket(*profile))
        join(s)
        return s,p
    def req(s,n,**values):
        return call(s,n,39,**values)
    try:
        mine=ident.create_profile("私服月亮")
        sock,pid=connect(mine)
        with sock:
            with realm.lock:
                balance=db.get_item_detail(pid,124)
                original=pb.ItemDetail.FromString(balance).main_item.base_item.num if balance else 0
            assert req(sock,"CollectMoon",moon_id=11001001).status==pb.StatusCode_COLLECT_MOON_NOT_MATCH
            assert req(sock,"ChangeSceneChannel",scene_id=1).status==pb.StatusCode_OK
            assert not req(sock,"GetCollectMoonInfo",scene_id=1).collected_moon_ids
            assert req(sock,"CollectMoon",moon_id=10801001).status==pb.StatusCode_COLLECT_MOON_NOT_MATCH
            assert req(sock,"CollectMoon",moon_id=11002001).status==pb.StatusCode_COLLECT_MOON_NOT_MATCH
            first=req(sock,"CollectMoon",moon_id=11001001)
            assert first.status==pb.StatusCode_OK and first.moon_id==11001001
            assert [(i.main_item.item_id,i.main_item.base_item.num) for i in first.rewards]==[(124,5)]
            retried=req(sock,"CollectMoon",moon_id=11001001)
            assert retried.status==pb.StatusCode_OK and retried.moon_id==first.moon_id and not retried.rewards
            assert req(sock,"EmotionMoonInteract",emotion_moon_id=11001001).status==pb.StatusCode_BAD_REQ
            for _ in range(2):
                e=req(sock,"EmotionMoonInteract",emotion_moon_id=11101001)
                assert e.status==pb.StatusCode_OK and e.info.interacted and e.info.moon_id==11101001
            with realm.lock,db.conn:
                # A migrated role can retain identifiers in the original of-ps CSV record.
                db.conn.execute("INSERT INTO player_kv VALUES(?,'collected_moons','ids',?)",(pid,b'11001002,11002002'))
            inherited=req(sock,"CollectMoon",moon_id=11001002)
            assert inherited.status==pb.StatusCode_OK and not inherited.rewards
            info=req(sock,"GetCollectMoonInfo",scene_id=1)
            assert list(info.collected_moon_ids)==[11001001,11001002] and [(m.moon_id,m.interacted) for m in info.emotion_moons]==[(11101001,True)]
            info=req(sock,"GetCollectMoonInfo",scene_id=2)
            assert list(info.collected_moon_ids)==[11002002] and not info.emotion_moons
            for definition in res.index("CollectionItem","collection_item").values():
                kind=definition.get("new_collection_type")
                if kind in (10,11):
                    assert moon_scene(definition["i_d"],kind) in {1,2,3,4,5,1000,1001,1002,1003}
            for scene,small,big in ((1000,11050001,11150001),(1001,11051001,11251001),
                                    (1002,11052001,11252001),(1003,11053001,11153001)):
                assert req(sock,"ChangeSceneChannel",scene_id=scene).status==pb.StatusCode_OK
                assert not req(sock,"GetCollectMoonInfo",scene_id=scene).collected_moon_ids
                assert req(sock,"CollectMoon",moon_id=small).rewards[0].main_item.base_item.num==5
                assert req(sock,"EmotionMoonInteract",emotion_moon_id=big).info.interacted
                info=req(sock,"GetCollectMoonInfo",scene_id=scene)
                assert list(info.collected_moon_ids)==[small] and [m.moon_id for m in info.emotion_moons]==[big]
            with realm.lock:
                money=pb.ItemDetail.FromString(db.get_item_detail(pid,124)).main_item.base_item.num
                assert money==original+25
            items=set(req(sock,"GetCollectItemIds").item_ids)
            assert 101001 in items and 124 in items and not {11001001,11101001}.intersection(items)
            with realm.lock,db.conn:
                db.set_item_detail(pid,make_item(5012001,1,pid).SerializeToString(),5012001)
                db.set_item_detail(pid,make_item(5012001,0,pid).SerializeToString(),5012001)
            assert 5012001 in req(sock,"GetCollectItemIds").item_ids
            check_instance_history(realm, sock, pid)
        peer=ident.create_profile("独立月亮")
        sock,other=connect(peer)
        with sock:
            assert not req(sock,"GetCollectMoonInfo",scene_id=1).collected_moon_ids
            assert not req(sock,"GetCollectMoonInfo",scene_id=1).emotion_moons
            assert 5012001 not in req(sock,"GetCollectItemIds").item_ids
        realm.stop()
        realm.start()
        sock,_=connect(mine)
        with sock:
            assert list(req(sock,"GetCollectMoonInfo",scene_id=1).collected_moon_ids)==[11001001,11001002]
            assert list(req(sock,"GetCollectMoonInfo",scene_id=1001).collected_moon_ids)==[11051001]
            assert 5012001 in req(sock,"GetCollectItemIds").item_ids
    finally:
        realm.stop()
    print("PASS collected item history, moon reward once, emotion interaction, imported record, per-world and per-role isolation.")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",type=Path,required=True)
    with TemporaryDirectory() as state:
        run(Path(state),parser.parse_args().resources)
