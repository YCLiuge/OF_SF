"""Exercise the always-open calendar through the retail requests and original asset formats."""
import argparse
from datetime import datetime, timedelta
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch

from local_game_service import LocalGameService, MsgId, pb
from local_identity import LocalIdentity
from private_shop import balance
import realm_events
import realm_gacha
from realm_event_cycles import CN
from realm_permanent_events import activities, entrances, legacy_plan, WINDOW
from realm_plaza import validate
from test_game_realm import login
from test_native_events import rpc, NOTICES, toggled


MOON = 260815020
DAILY_GOAL = 80401125
WHEELS = {26012910, 260715013}
OPEN_MODE = {"mode":"permanent","events":[]}


def run(root, resources):
    identity = LocalIdentity(root / "identity.sqlite3")
    accounts = [identity.create_profile(name) for name in ("中秋常驻","中秋重登","跨端招募")]
    service = LocalGameService(identity,root,resources,port=0)
    keys = {**NOTICES, MsgId.ActivityTurntableDataNotice:pb.ActivityTurntableDataNotice}
    clock = [datetime(2026,12,3,12,tzinfo=CN)]
    toggle = {"id":26012910,"enabled":False,"opens_at":None,"closes_at":None}
    sakura = {"id":5082, "enabled":True, "opens_at":"2026-11-28 00:00:00", "closes_at":"2026-12-04 23:59:59"}
    original = {"events":[toggle, sakura]}
    realm_events.configure(root,original)
    realm_gacha.configure(root,{"pools":[]})

    def connect(index, version):
        sock,_,pid = login(service.port,identity.issue_ticket(*accounts[index]),resource_version=version)
        _,first = rpc(sock,"PlayerMainData",3,notices=keys)
        _,last = rpc(sock,"PlayerPing",4,notices=keys)
        return sock,pid,first+last

    def receipt(sock, packet, pool=1, goal=DAILY_GOAL):
        return rpc(sock,"ActivityRegularReward",packet,activity_id=MOON,param=goal,pool_type=pool)[0]

    def total(pid, iid):
        with service.lock:
            item = balance(pid, iid)
            return item.main_item.base_item.num if item is not None else 0

    with patch("private_shop.now",side_effect=lambda:clock[0]):
        service.start()
        try:
            config = {**original,"mode":"permanent"}
            assert realm_events.configure(root,config) == config
            assert realm_events.configure(root) == config
            with_late,pid,frames = connect(0,"2026-11-25-19-54-41")
            early,peer,others = connect(1,"2026-11-07-22-39-35")
            with with_late as sock, early:
                opened = toggled(frames, True)
                assert {MOON,*WHEELS}.issubset(opened)
                assert 5082 in opened and 4001 not in opened
                wheel_ids = {part.activity_id for frame in frames if isinstance(frame,pb.ActivityTurntableDataNotice)
                             for part in frame.activities}
                assert wheel_ids == {r["i_d"] for r in activities().values() if r.get("new_activity_type")==6}
                assert len(wheel_ids)==50
                assert 260430030 not in opened
                assert sum(activities()[aid].get("new_activity_type")==3 for aid in opened)==1
                assert sum(activities()[aid].get("new_activity_type")==9 for aid in opened)==1
                notice = next(i for f in frames if isinstance(f,pb.ActivityRegularDataNotice) for i in f.info if i.activity_id==MOON)
                assert DAILY_GOAL in {g.achieve_id for g in notice.daily_achieve}
                assert len(notice.pool_achieve)==10
                assert len(rpc(sock,"GachaList",5)[0].gachas)==115
                assert len(rpc(early,"GachaList",5)[0].gachas)==51
                assert rpc(sock,"ChooseGacha",6,gacha_id=9000,choose_gacha_pool=3008)[0].status == pb.StatusCode_OK
                assert rpc(sock,"Gacha",7,gacha_id=9000,is_single=True)[0].status == pb.StatusCode_OK
                assert rpc(sock,"Gacha",8,gacha_id=903008,is_single=True)[0].status == pb.StatusCode_OK
                assert rpc(sock,"ActivityTurntableDraw",9,activity_id=26012910,draw_times=1)[0].status==pb.StatusCode_OK
                before,other = total(pid,6046), total(peer,6046)
                assert receipt(sock,10,pool=3).status == pb.StatusCode_BAD_REQ
                assert receipt(sock,11,pool=3,goal=80401160).status == pb.StatusCode_BAD_REQ
                response = receipt(sock,12)
                assert response.status==pb.StatusCode_OK and len(response.rewards)==2
                assert not receipt(sock,13).rewards and total(pid,6046)==before+15 and total(peer,6046)==other
            from client_build_catalog import NOVEMBER_PATCH, STEAM_BASE, STEAM_NOVEMBER, private_package_version
            from realm_steam_recruit import catalog, national_equivalents
            early_ids, editions, groups = catalog()
            for version, expected in ((NOVEMBER_PATCH, 67),(STEAM_BASE, 31),(STEAM_NOVEMBER, 48)):
                socket, steam_pid, initial = connect(2,private_package_version("1a2b3c4d",version))
                with socket:
                    listed = {r.gacha_id for r in rpc(socket,"GachaList",20)[0].gachas}
                    assert len(listed)==expected, (version,len(listed))
                    if version == NOVEMBER_PATCH:
                        continue
                    assert MOON in toggled(initial,True) and 7001 in toggled(initial,True)
                    claimed = receipt(socket,19)
                    assert claimed.status == pb.StatusCode_OK and len(claimed.rewards) == (2 if version == STEAM_BASE else 0)
                    assert rpc(socket,"ActivityTurntableDraw",25,activity_id=7001,draw_times=1)[0].status == pb.StatusCode_OK
                    assert listed == (early_ids if version == STEAM_BASE else early_ids.union(editions))
                    assert rpc(socket,"ChooseGacha",21,gacha_id=9000,choose_gacha_pool=3008)[0].status == pb.StatusCode_BAD_REQ
                    alias = national_equivalents()[3002]
                    configured = realm_gacha.featured_pool(alias)
                    realm_gacha.configure(root,{"pools":[{**configured,"pity":1}]})
                    tickets = total(steam_pid,110)
                    response = rpc(socket,"Gacha",22,gacha_id=3002,is_single=True)[0]
                    assert response.status==pb.StatusCode_OK and response.info.gacha_id==3002
                    assert response.items[0].main_item.item_id==groups[editions[3002]]["items"][0]["item_i_d"]==401003
                    assert total(steam_pid,110)==tickets-1
                    assert rpc(socket,"GachaRecord",23,gacha_id=3002,page=1)[0].records[0].item_id==401003
                    assert rpc(socket,"Gacha",24,gacha_id=4000,is_single=False)[0].status == pb.StatusCode_OK
            realm_gacha.configure(root,{"pools":[]})
            service.stop()
            service.start()
            resumed,_,frames = connect(0,"2026-11-25-19-54-41")
            with resumed as sock:
                assert any(g.is_reward for f in frames if isinstance(f,pb.ActivityRegularDataNotice)
                           for e in f.info if e.activity_id==MOON for g in e.daily_achieve if g.achieve_id==DAILY_GOAL)
                assert not receipt(sock,14).rewards
                clock[0] += timedelta(days=1)
                assert len(receipt(sock,15).rewards)==2 and total(pid,6046)==before+30
                assert realm_events.configure(root,{"mode":"calendar",**original}) == original
                assert receipt(sock,16).status==pb.StatusCode_Activity_Close
                assert not rpc(sock,"GachaList",17)[0].gachas
        finally:
            service.stop()
    assert validate(legacy_plan({"activity_mode":"permanent"}))["activities"]
    print("PASS permanent native activity openings, 50 wheels, shared selectors, national 51/67/115 and Steam 31/48 recruits, original Steam ticket/featured pity/history, period claims, restart, daily reset and calendar restore.")


def check_assets(root, extra_roots):
    import plaza_assets as assets
    from test_native_blessing_calendar import inspect_bundle
    instant = datetime(2026,12,3,12,tzinfo=CN)
    windows = entrances(instant.date())
    catalogs = {assets.STOCK_BUNDLE:51, assets.EVENING_BUNDLE:115}
    if extra_roots:
        catalogs.update({assets.NOVEMBER_BUNDLE:67, assets.STEAM_BUNDLE:31, assets.STEAM_NOVEMBER_BUNDLE:48})
    for digest,count in catalogs.items():
        stock = next(p for r in [root,*extra_roots] if (p:=r/(digest+".bundle")).is_file()).read_bytes()
        patched,_ = assets.updated_bundle(stock,{"activity_mode":"permanent","permanent_activities":windows})
        node = inspect_bundle(patched)
        def table(name):
            marker = struct.pack("<I",len(name)) + name.encode() + bytes((-len(name))%4)
            start = node.index(marker)+len(marker)
            length, = struct.unpack_from("<I",node,start)
            a,b = next((a,b) for field,a,b in assets._fields(node,start+4,start+4+length) if field==1)
            result = {}
            for _,a,b in assets._fields(node,a,b):
                values = {field:(node[v:z] if z else v) for field,v,z in assets._fields(node,a,b)}
                result[values[1]] = values
            return result
        recruit, events = table("Gacha"),table("Activity")
        assert len(recruit)==count
        assert all((row[3],row[4])==tuple(v.encode() for v in WINDOW) for row in recruit.values() if 3 in row)
        if digest not in (assets.STEAM_BUNDLE, assets.STEAM_NOVEMBER_BUNDLE):
            assert all((events[k][3], events[k][4])==tuple(v.encode() for v in WINDOW) for k in {MOON,*WHEELS})
        else:
            from realm_permanent_events import STEAM_SHARED
            assert all((events[k][3],events[k][4])==tuple(v.encode() for v in windows[k])
                       for k in STEAM_SHARED if 3 in events[k])
    print("PASS original client date windows and full native recruit catalogs:", list(catalogs.values()))


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",required=True,type=Path)
    parser.add_argument("--asset-dir",type=Path)
    parser.add_argument("--extra-asset-dir",type=Path,action="append",default=[])
    args=parser.parse_args()
    with TemporaryDirectory() as temporary:
        run(Path(temporary),args.resources)
    if args.asset_dir:
        check_assets(args.asset_dir,args.extra_asset_dir)
