"""Personal CN v1.5/v1.9 backups, transactional ownership and native save visibility."""
import argparse
from contextlib import closing,contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
import zipfile

from local_identity import LocalIdentity
from local_game_service import LocalGameService,MsgId,pb
from local_game_wire import encode,receive
from private_badge_tree import RUN_UNLOCK
from private_entitlements import CHAT_EMOTES_WITHOUT_SPRITES, FURNITURE_COPIES
from private_profiles import create_profile_server
from save_import_data import project_file
from test_private_profiles import request
from test_game_realm import login, next_msg
from test_observed_initialization import call as native_call, receive_reply
from utils import db


def synthetic():
    def packet(name,data):
        return {"name":name,"frames":[{"ok":True,"decoded":{"status":{"v":1},**data}}]}
    return {"format":"overfield-snapshot/1","phone":"DO-NOT-COPY","decoded":{
        "main":packet("PlayerMainDataRsp",{"player_name":"旧服角色甲","account_type":9999,"player_id":3129754,"player_label":4444444,
            "level":20,"exp":322,"world_level":2,"team":{"char1":101001},
            "characters":[{"character_id":101001,"level":17,"max_level":20,"star":1,"exp":21,
                           "equipment_presets":[{"weapon":986654321}],"in_use_outfit_preset_index":2,
                           "outfit_presets":[{"preset_index":2,"pend_top":4200744,"pend_up_face":4011044,
                                    "pend_down_face":4200045,"clothes":4011013,"clothes_dye_scheme_index":1,
                                    "outfit_hide_info":{"hide_braid":True,"hide_orn":True}},
                                   {"preset_index":0,"hair":4011012,"hair_dye_scheme_index":23,
                                    "pend_top":4011013}]}],
            "quest_detail":{"quests":[{"quest_id":100011,"status":{"v":3},"complete_count":1,
                           "conditions":[{"condition_id":11000111,"progress":1,"status":{"v":3}}]}],
                           "chapters":[{"chapter_id":10000,"rewarded_story_ids":[1000001]}]}}),
        "pack":packet("PackNotice",{"items":[{"main_item":{"item_id":5012011,"base_item":{"item_id":5012011,"num":53}}},
            {"main_item":{"item_id":101,"base_item":{"item_id":101,"num":43584}}},
            {"main_item":{"item_id":101,"weapon":{"weapon_id":1101104,"instance_id":986654321,"level":11,"star":2}}}]}),
        "ach":packet("WorldLevelAchieveListRsp",{"unlock_world_levels":[0,1,2,3,4,5,6],
                    "achieves":[{"achieve_id":16000201,"count":22}]}),
        "chat":packet("PlayerChatNotice",{"name":"DO-NOT-COPY"})},
        "customisation":{"dye":{"outfitsData":[{"outfit_id":4011013,"schemes":[{"scheme_index":0,"is_un_lock":True,
                     "colors":[{"pos":1,"r":50,"g":60,"b":70}]},{"scheme_index":1,"is_un_lock":True,
                     "colors":[{"pos":1,"r":20,"g":40,"b":80}]}]}]}}}


@contextmanager
def world(base,resources):
    identity=LocalIdentity(base/"identity.sqlite3")
    game=LocalGameService(identity,base,resources,port=0);game.start()
    api=create_profile_server(identity,port=0,allow_registration=True)
    api.accounts.imports.game=game
    thread=Thread(target=api.serve_forever,kwargs={"poll_interval":.02},daemon=True)
    thread.start()
    try:yield api.server_port,game
    finally:
        api.shutdown();api.server_close();thread.join();game.stop()


def read_inherited_role(client,catalog):
    """Check the inventory and unlock lists actually delivered to the original client."""
    client.sendall(encode(MsgId.PlayerMainDataReq,pb.PlayerMainDataReq().SerializeToString(),3))
    stocked=set()
    actions=set()
    main=scene=None
    for _ in range(300):
        header,raw=receive(client)
        if header.msg_id==MsgId.PlayerMainDataRsp:
            main=pb.PlayerMainDataRsp.FromString(raw)
        elif header.msg_id==MsgId.SceneDataNotice:
            scene=pb.SceneDataNotice.FromString(raw)
        elif header.msg_id==MsgId.PackNotice:
            for detail in pb.PackNotice.FromString(raw).items:
                item=detail.main_item
                if (item.HasField("outfit") and item.outfit.outfit_id==item.item_id
                        or item.HasField("base_item") and item.base_item.num>0):
                    stocked.add(item.item_id)
        elif header.msg_id==MsgId.AchieveActionUnLockNotice:
            actions.update(pb.AchieveActionUnLockNotice.FromString(raw).action_id_lst)
        elif header.msg_id==MsgId.ChatUnLockExpressionNotice:
            assert set(pb.ChatUnLockExpressionNotice.FromString(raw).expression_id)==catalog.emoji.difference(CHAT_EMOTES_WITHOUT_SPRITES)
            break
    else:
        raise AssertionError("Missing complete native collection notices")
    assert main is not None and scene is not None and main.scene_id==scene.data.scene_id
    assert actions==catalog.menu_actions
    assert stocked.issuperset(catalog.items) and stocked.issuperset(catalog.head_stickers)
    assert RUN_UNLOCK in stocked
    heads=native_call(client,"UnlockHeadList")
    assert heads.status==pb.StatusCode_OK and set(heads.heads)==set(catalog.head_stickers)
    return main,scene


def run(root,resources):
    folder=root/"export";folder.mkdir()
    fixture=synthetic()
    from save_import_data import project
    assert "pets" not in project(fixture) and "profile_sign" not in project(fixture)
    from copy import deepcopy
    from private_chat_text import ProtectedChat,profile_signature
    sig="<#12Ab34>相遇🌙"
    base=fixture["decoded"]["main"]["frames"][0]["decoded"]
    base.update(sign=sig,hide_value=3)
    assert project(fixture)["profile_sign"]=={"text":sig,"hidden":True}
    cases=deepcopy(fixture); frames=cases["decoded"]["main"]["frames"]
    frames.append(deepcopy(frames[0]));frames[-1]["decoded"]["sign"]="另一条"
    assert "profile_sign" not in project(cases)
    frames.pop()
    for value in ("login_token="+("a"*20),"<sprite=0>","🌙"*31,None,12,"\udfff"):
        frames[0]["decoded"]["sign"]=value
        assert "profile_sign" not in project(cases)
    frames[0]["decoded"]["sign"]="";assert project(cases)["profile_sign"]["text"]==""
    del frames[0]["decoded"]["sign"]
    cases["decoded"]["friend"]={"name":"OtherPlayerInfoRsp","frames":[{"ok":True,"decoded":{
        "status":{"v":1},"other_info":{"sign":"另一个玩家的签名"}}}]}
    assert "profile_sign" not in project(cases)
    assert profile_signature("private<#010203>value",guard=ProtectedChat("privatevalue")) is None
    assert profile_signature("<sprite=0>")=="＜sprite=0＞"
    assert profile_signature("</color=x>")=="＜/color=x＞"
    def record(name,data):
        return {"name":name,"frames":[{"ok":True,"decoded":{"status":{"v":1},**data}}]}
    chair, source_chair = 5042202, 230000000001
    source_position = {"x":-123,"y":35,"z":456,"decimal_places":2}
    source_rotation = {"x":-20,"y":160,"z":-40,"decimal_places":1}
    furniture = {"furniture_id":str(source_chair),"furniture_item_id":chair,"pos":source_position,
                 "rotation":source_rotation,"layer_num":2}
    fixture["decoded"]["own_home"] = record("SceneDataNotice", {"data": {"scene_id":9999,"channel_id":4444444,
        "scene_garden_data":{"garden_furniture_info_map":{str(source_chair): furniture,
            str(source_chair+1):dict(furniture, furniture_id=source_chair+1),
            str(source_chair+2):dict(furniture, furniture_id=source_chair+2),
            str(source_chair+3):dict(furniture, furniture_id=source_chair+3)},
            "furniture_player_map":{str(source_chair+2):7777777},
            "other_player_furniture_info_map":{str(source_chair+3):{"player_id":7777777}}}}})
    fixture["decoded"]["foreign_home"] = record("SceneDataNotice", {"data": {"scene_id":9999,"channel_id":4321987,
        "players":[{"player_id":3129754}],"scene_garden_data":{"garden_furniture_info_map":{str(source_chair):furniture}}}})
    assert project(fixture)["home"]==[[1,chair,[-123,35,456,2],[-20,160,-40,1],2],
                                     [2,chair,[-123,35,456,2],[-20,160,-40,1],2]]
    without_home=deepcopy(fixture);del without_home["decoded"]["own_home"]
    assert "home" not in project(without_home)
    for template,count in ((chair,FURNITURE_COPIES+4),(5001,25)):
        fixture["decoded"]["pack"]["frames"][0]["decoded"]["items"].append({
            "main_item":{"item_id":template,"base_item":{"item_id":template,"num":count}}})
    fixture["decoded"]["pet_capacity"]=record("PetWarehouseLimitNotice",{"warehouse_limit":100})
    assert "pets" not in project(fixture)
    pet={"item_id":200001009,"instance_id":986654322,"name":"雪团","level":1,"nature_id":132,
         "integrity_id":100030,"integrity":[{"attr":{"v":5},"value":14}],"special_color":True,
         "catch_scene_id":1,"catch_area_id":1001,"catch_time":1770000000,"size":243,"weight":162840}
    fixture["decoded"]["main"]["frames"][0]["decoded"]["pet_instance_id"]=pet["instance_id"]
    fixture["decoded"]["pack"]["frames"][0]["decoded"]["items"].append({"main_item":{"item_id":pet["item_id"],"pet":pet}})
    fixture["decoded"]["pet_page"]=record("GetPetRsp",{"total_num":3,"pets":[pet]})
    fixture["decoded"]["pet_capacity"]=record("PetWarehouseLimitNotice",{"warehouse_limit":125})
    # The v1.9 tool emits three flat ZIP members. A full pet page can repeat the pet from PackNotice.
    complete=deepcopy(fixture)
    complete["tool"]="backup.js v1.2"
    page=[dict(pet,instance_id=pet["instance_id"]+i,size=pet["size"]+i) for i in range(3)]
    complete["decoded"]["pet_page"]=record("GetPetRsp",{"total_num":3,"end_index":3,"pets":page})
    full_zip=root/"complete-export.zip"
    with zipfile.ZipFile(full_zip,"w",zipfile.ZIP_DEFLATED) as f:
        f.writestr("SUMMARY.md","Fixture")
        f.writestr("snapshot.json",json.dumps(complete))
        f.writestr("private-server-import.json","DO-NOT-COPY")
    complete_data=project_file(full_zip)
    complete_data["identity"]["public_label"]=complete_data["identity"].pop("uid")
    assert len(complete_data["pets"]["entries"])==3 and sum(p["active"] for p in complete_data["pets"]["entries"])==1
    rod_id, axe_id, weapon_id = 2998123456, 2998123450, 2986654321
    base.update(phone_background=8203, phone_case=7019)
    actor=base["characters"][0]
    actor["equipment_presets"][0]["weapon"]={"v":str(weapon_id)}
    fixture["decoded"]["pack"]["frames"][0]["decoded"]["items"][2]["main_item"]["weapon"]["instance_id"]=str(weapon_id)
    actor["character_appearance"]={"fishing_rod_instance_id":str(rod_id),"logging_axe_instance_id":str(axe_id),
                                    "badge":5001,"umbrella_id":4000}
    fixture["decoded"]["pack"]["frames"][0]["decoded"]["items"].append({"main_item":{"item_id":1006005,
        "weapon":{"weapon_id":1006005,"instance_id":rod_id,"level":25,"star":1,"durability":321}}})
    fixture["decoded"]["rod_inventory"]=record("GetWeaponRsp",{"weapons":[
        {"weapon_id":1006006,"instance_id":rod_id+1,"level":16,"star":1,"durability":202},
        {"weapon_id":1006010,"instance_id":rod_id+2,"level":1,"star":1},
        {"weapon_id":1002002,"instance_id":axe_id,"level":1,"star":1}]})
    history_stamp = 1760976000
    fixture["decoded"]["book"] = record("GetAchieveOneGroupRsp", {"current_group_achieve_info": {
        "group_id": 60010000, "rewarded_achieve_id_lst": [60010012],
        "finish_achieve_lst": [{"achieve_id": 60010012, "finish_time": history_stamp}]}})
    (folder/"snapshot.json").write_text(json.dumps(fixture),encoding="utf8")
    (folder/"private-server-import.json").write_text("DO-NOT-COPY",encoding="utf8")
    archive=root/"export.zip"
    with zipfile.ZipFile(archive,"w") as f:
        for path in folder.iterdir():f.write(path,"slot/"+path.name)
    data=project_file(archive)
    assert all(project_file(p)==data for p in (folder,folder/"snapshot.json",folder/"private-server-import.json"))
    assert data["identity"] == {"uid":4444444,"nickname":"旧服角色甲"}
    assert not any(secret in json.dumps(data) for secret in ("DO-NOT-COPY","986654322",str(weapon_id),str(rod_id),str(axe_id),str(source_chair)))
    with zipfile.ZipFile(root/"ambiguous.zip","w") as f:
        for name in ("a","b"):f.writestr(name+"/snapshot.json","{}")
    try:project_file(root/"ambiguous.zip");raise AssertionError("multiple snapshots accepted")
    except ValueError:pass
    data["identity"]["public_label"] = data["identity"].pop("uid")
    missing_trophy, missing_trophy_with_stock = 5046031, 5046032
    data["home"].extend([
        [3, missing_trophy, [0,0,0,0], [0,0,0,0], 0],
        [4, missing_trophy_with_stock, [0,0,0,0], [0,0,0,0], 0],
    ])
    data["stacks"].append([missing_trophy_with_stock, 7])
    credentials={"username":"import_test_a","password":"private-example-pass"}
    other={"username":"import_test_b","password":"private-example-pass"}
    state=root/"realm";state.mkdir()
    def call(action,body):
        return request(port,"POST","/local/v1/accounts/"+action,body)
    with world(state,resources) as (port,game):
        a=call("register",{**credentials,"nickname":"本服角色甲"})[1]
        b=call("register",{**other,"nickname":"本服角色乙"})[1]
        auth={"import_ticket":a["import_ticket"]};wrong={"import_ticket":b["import_ticket"]}
        assert a["import_expires_in"]==600
        assert call("import-preview",{"import_ticket":a["ticket"],"data":data})[0]==401
        assert call("import-preview",{**auth,"data":{**data,"gm":999}})[0]==400
        older=deepcopy(data)
        older["heroes"][0][6]=[[0,4011012,4011013,0,0,0,0,0]]
        older["player"][2]=6
        assert call("import-preview",{**auth,"data":older})[0]==200
        stored_preview=db.conn.execute("SELECT plan FROM private_import_preview WHERE slot=?",(a["slot"],)).fetchone()[0]
        assert json.loads(stored_preview)["player"][2] == 5
        older["player"][2]=7
        assert call("import-preview",{**auth,"data":older})[0]==400
        duplicate=deepcopy(data)
        duplicate["heroes"][0][6][1][0]=2
        assert call("import-preview",{**auth,"data":duplicate})[0]==400
        assert call("import-preview",{**auth,"data":{**data,"stacks":[[1,True]]}})[0]==400
        assert call("import-preview",{**auth,"data":{**data,"home":[data["home"][0]]*2}})[0]==400
        bad_layout=deepcopy(data["home"])
        bad_layout[0][3][3]=10
        assert call("import-preview",{**auth,"data":{**data,"home":bad_layout}})[0]==400
        old_layout=[[31,chair,-123,35,456,160,2]]
        assert call("import-preview",{**auth,"data":{**data,"home":old_layout}})[1]["counts"]["家园家具"]==1
        assert call("import-preview",{**auth,"data":data,"slot":b["slot"]})[0]==400
        status,info=call("import-preview",{**auth,"data":data})
        assert status==200 and info["eligible"] and info["counts"]["探索员"]==1,info
        assert info["counts"]["可恢复宠物"]==1 and info["counts"]["缺少可用明细的宠物"]==2
        assert info["counts"]["成就获得日期"] == 1
        assert info["counts"]["家园家具"]==2 and info["counts"]["外观选择"]==6
        assert info["counts"]["转入仓库的未实装家具"] == 2
        assert any("共 3 只" in msg and "明细 1 只" in msg for msg in info["warnings"])
        assert db.conn.execute("SELECT COUNT(*) FROM private_slots").fetchone()[0]==0
        key={"preview_id":info["preview_id"]}
        assert call("import-apply",{**wrong,**key})[0]==409
        with patch("save_import_gameplay.restore",side_effect=ValueError("rollback")):
            assert call("import-apply",{**auth,**key})[0]==400
        assert db.conn.execute("SELECT COUNT(*) FROM private_slots").fetchone()[0]==0
        assert call("import-apply",{**auth,**key})[0]==200
        assert call("import-apply",{**auth,**key})[0]==200
        assert call("import-undo",wrong)[0]==409
        pid=db.conn.execute("SELECT player_id FROM private_slots WHERE slot=?",(a["slot"],)).fetchone()[0]
        from private_world_levels import state as world_levels
        assert world_levels(pid)[1:] == (2, 5)
        assert db.conn.execute("SELECT sign,hide_value&2 FROM players WHERE player_id=?",(pid,)).fetchone()==(sig,2)
        from private_pets import capacity,owned_pets
        equipped_pet,=db.get_players_info(pid,"pet_instance_id")
        companion,=owned_pets(pid)
        assert equipped_pet==companion.instance_id and equipped_pet!=986654322 and capacity(pid)==125
        assert companion.name=="雪团" and companion.integrity[0].value==14 and companion.special_color
        assert (companion.catch_scene_id,companion.catch_time,companion.size,companion.weight)==(1,1770000000,243,162840)
        assert pid>=1000001 and pid!=4444444
        layout=db.get_furniture(9999,4444444)
        assert len(layout)==2 and {entry[2] for entry in layout}=={pid} and not db.get_furniture(9999,pid)
        for _,_,_,fid,raw in layout:
            item=pb.FurnitureDetailsInfo.FromString(raw)
            assert item.furniture_id==fid and fid!=source_chair and item.furniture_item_id==chair and item.layer_num==2
            assert (item.pos.x,item.pos.y,item.pos.z,item.pos.decimal_places)==(-123,35,456,2)
            assert (item.rotation.x,item.rotation.y,item.rotation.z,item.rotation.decimal_places)==(-20,160,-40,1)
        assert db.conn.execute("SELECT furniture_num FROM garden_info WHERE player_id=?",(pid,)).fetchone()==(2,)
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,chair)).main_item.base_item.num==FURNITURE_COPIES+2
        assert pb.ItemDetail.FromString(db.get_item_detail(pid, missing_trophy)).main_item.base_item.num == 1
        assert pb.ItemDetail.FromString(db.get_item_detail(pid, missing_trophy_with_stock)).main_item.base_item.num == 7
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,5001)).main_item.base_item.num==1
        assert db.get_players_info(pid,"phone_background,team_leader_badge")==[8203,5001]
        from private_appearance import phone_case
        assert phone_case(pid)==7019
        assert db.conn.execute("SELECT player_name,level,exp FROM players WHERE player_id=?",(pid,)).fetchone()==("旧服角色甲",20,322)
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,5012011)).main_item.base_item.num==53
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,101)).main_item.base_item.num==1000000
        hero=pb.Character.FromString(db.get_characters(pid,101001)[0])
        assert (hero.character_appearance.badge,hero.character_appearance.umbrella_id)==(5001,4000)
        axe=hero.character_appearance.logging_axe_instance_id
        assert axe and axe!=axe_id
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,instance_id=axe)).main_item.weapon.weapon_id==1002002
        assert sum(pb.ItemDetail.FromString(raw).main_item.weapon.weapon_id==1002002
                   for raw in db.get_item_detail(pid,table="items_s"))==1
        imported_rod=hero.character_appearance.fishing_rod_instance_id
        assert imported_rod and imported_rod!=rod_id
        weapon=pb.ItemDetail.FromString(db.get_item_detail(pid,instance_id=imported_rod)).main_item.weapon
        assert (weapon.weapon_id,weapon.durability)==(1006005,321)
        unbound=[pb.ItemDetail.FromString(raw).main_item.weapon for raw in db.get_item_detail(pid,table="items_s")]
        assert any(w.weapon_id==1006006 and (w.level,w.durability)==(16,202) for w in unbound)
        assert any(w.weapon_id==1006010 and w.durability==0 for w in unbound)
        assert info["counts"]["探索员鱼竿"]==1 and info["counts"]["鱼竿耐久"]==3
        selected=hero.outfit_presets[hero.in_use_outfit_preset_index]
        assert (selected.preset_index,selected.pend_top,selected.pend_up_face)==(2,4200744,4011044),selected
        assert selected.pend_down_face==4200045 and selected.clothes_dye_scheme_index==1
        assert selected.outfit_hide_info.hide_orn and selected.outfit_hide_info.hide_braid
        assert hero.outfit_presets[0].hair==4011012 and hero.outfit_presets[0].hair_dye_scheme_index==0
        assert hero.outfit_presets[0].pend_top==0
        assert hero.level==17 and db.get_players_info(pid,"team")[0]==(101001,0,0)
        equipped=hero.equipment_presets[0].weapon
        item=pb.ItemDetail.FromString(db.get_item_detail(pid,instance_id=equipped)).main_item.weapon
        assert equipped!=weapon_id and item.wearer_id==101001 and item.level==11 and item.star==2
        assert pb.Quest.FromString(db.get_quest(pid,100011)).status==3
        assert pb.Chapter.FromString(db.get_chapter(pid,10000)).rewarded_story_ids==[1000001]
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,4011013)).main_item.outfit.dye_schemes[0].colors[0].green==60
        assert pb.Achieve.FromString(db.get_achieve(pid,16000201)).count>=22
        with db.conn:db.conn.execute("UPDATE private_import_tickets SET expires=0 WHERE hash=?",(hashlib.sha256(a["import_ticket"].encode()).digest(),))
        assert call("import-undo",auth)[0]==401
        # Simulate an unsealed legacy import which applied rank 6 before the server update.
        with db.conn:
            db.conn.execute("UPDATE players SET world_level=6 WHERE player_id=?", (pid,))
            saved = db.conn.execute("SELECT applied FROM private_import_delta WHERE slot=? AND kind='level'", (a["slot"],)).fetchone()[0]
            old_values = json.loads(saved)
            old_values[2] = 6
            db.conn.execute("UPDATE private_import_delta SET applied=? WHERE slot=? AND kind='level'",
                            (json.dumps(old_values), a["slot"]))
    with world(state,resources) as (port,game):
        new=call("login",credentials)[1];auth={"import_ticket":new["import_ticket"]}
        assert call("import-apply",{**auth,**key})[0]==200
        # Roll back just signature visibility, not independently changed privacy flags.
        with db.conn:db.conn.execute("UPDATE players SET hide_value=hide_value|4 WHERE player_id=?",(pid,))
        assert call("import-undo",auth)[0]==200 and call("import-undo",auth)[0]==200
        assert world_levels(pid)[1:] == (0, 0)
        assert not db.get_furniture(9999,4444444)
        assert db.conn.execute("SELECT furniture_num FROM garden_info WHERE player_id=?",(pid,)).fetchone()==(0,)
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,chair)).main_item.base_item.num==FURNITURE_COPIES
        assert phone_case(pid)==7000
        assert db.conn.execute("SELECT sign,hide_value&6 FROM players WHERE player_id=?",(pid,)).fetchone()==("",4)
        assert not db.conn.execute("SELECT 1 FROM player_kv WHERE player_id=? AND ns='achieve_finish' AND k='60010012'", (pid,)).fetchone()
        assert not db.conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system='achieve_one' AND key='60010012'", (pid,)).fetchone()
        stock=[pb.ItemDetail.FromString(raw).main_item.weapon for raw in db.get_item_detail(pid,table="items_s")]
        assert not any(w.weapon_id in (1006005,1006006,1006010) and (w.level>1 or w.durability==0) for w in stock)
        assert not list(owned_pets(pid)) and not db.get_players_info(pid,"pet_instance_id")[0] and capacity(pid)==100
        assert db.conn.execute("SELECT level FROM players WHERE player_id=?",(pid,)).fetchone()[0]==10
        assert pb.ItemDetail.FromString(db.get_item_detail(pid,5012011)).main_item.base_item.num==4
        info=call("import-preview",{**auth,"data":data})[1]
        assert info["eligible"] and call("import-apply",{**auth,"preview_id":info["preview_id"]})[0]==200
        client,_,_=login(game.port,new["ticket"])
        with closing(client):
            main,scene=read_inherited_role(client,game.entitlements)
            book = native_call(client, "GetAchieveOneGroup", group_id=60010000).current_group_achieve_info
            dates = {row.achieve_id: row.finish_time for row in book.finish_achieve_lst}
            assert dates[60010012] == history_stamp and dates[60010011] > 0 and dates[60010013] > 0
            assert list(book.rewarded_achieve_id_lst) == [60010012]
            assert main.sign==sig and main.hide_value&2
            assert native_call(client,"OtherPlayerInfo",player_id=main.player_id).other_info.sign==sig
            assert native_call(client,"ChangeSign",sign="玩家已修改").sign=="玩家已修改"
            assert main.pet_instance_id and main.pet_instance_id==next(owned_pets(pid)).instance_id
            visible=next(player for player in scene.data.players if player.player_id==main.player_id)
            assert (visible.pet_item_id,visible.pet_name)==(200001009,"雪团")
            rename=pb.PetRenameReq(pet_instance_id=main.pet_instance_id,name="雪球\u200b")
            client.sendall(encode(MsgId.PetRenameReq,rename.SerializeToString(),28))
            renamed=receive_reply(client,MsgId.PetRenameRsp,28,pb.PetRenameRsp)
            assert (renamed.status,renamed.name)==(pb.StatusCode_OK,"雪球")
            native_hero=next(h for h in main.characters if h.character_id==101001)
            native_look=native_hero.outfit_presets[native_hero.in_use_outfit_preset_index]
            assert native_look.clothes_dye_scheme_index==1 and native_look.pend_top==4200744 and native_look.outfit_hide_info.hide_braid
            assert main.level==20 and main.scene_id==9999 and main.player_name=="旧服角色甲" and main.player_id==pid and main.player_label==4444444
            assert main.phone_background==8203 and main.phone_case==7019
            assert native_call(client,"ChangeSceneChannel",scene_id=9999,channel_label=4444444).status==pb.StatusCode_OK
            home=next_msg(client,MsgId.SceneDataNotice,pb.SceneDataNotice).data.scene_garden_data
            assert len(home.garden_furniture_info_map)==2
            assert not call("import-preview",{**auth,"data":data})[1]["eligible"]
            assert call("import-undo",auth)[0]==409
        b=call("login",other)[1]
        second_auth={"import_ticket":b["import_ticket"]}
        assert call("import-apply",{**auth,"preview_id":info["preview_id"]})[0]==200
        assert db.conn.execute("SELECT sign FROM players WHERE player_id=?",(pid,)).fetchone()==("玩家已修改",)
        status,full_info=call("import-preview",{**second_auth,"data":complete_data})
        assert status==200 and full_info["counts"]["可恢复宠物"]==3 and not full_info["counts"].get("缺少可用明细的宠物",0)
        full_claim={**second_auth,"preview_id":full_info["preview_id"],
                    "identity":{"uid_mode":"new","nickname_mode":"local"}}
        for _ in range(2):
            assert call("import-apply",full_claim)[0]==200
        other_player=db.conn.execute("SELECT player_id FROM private_slots WHERE slot=?",(b["slot"],)).fetchone()[0]
        assert sorted(p.size for p in owned_pets(other_player))==sorted(p["size"] for p in page)
        with closing(login(game.port,b["ticket"])[0]):pass
        assert not call("import-preview",{"import_ticket":b["import_ticket"],"data":data})[1]["eligible"]
        assert db.conn.execute("SELECT sealed FROM private_import_receipt WHERE slot=?",(a["slot"],)).fetchone()[0]==1

    with world(state,resources) as (port,game):
        auth = {"import_ticket":call("login",credentials)[1]["import_ticket"]}
        wrong = {"import_ticket":call("login",other)[1]["import_ticket"]}
        evidence = deepcopy(data)
        evidence["player"] = [1,0,0]
        evidence["map_history"] = {"points":[[1,439]], "discoveries":[]}
        evidence["achievement_book"]["dates"].append([60010013,history_stamp + 86400])
        evidence["stacks"] = [[5012011,100000]]
        assert not call("import-preview",{**wrong,"data":evidence})[1]["eligible"]
        status,info=call("import-preview",{**auth,"data":evidence})
        assert status==200 and info["eligible"] and info["history_repair"] and "identity" not in info
        assert info["counts"]["地图探索进度"]==1
        body={**auth,"preview_id":info["preview_id"]}
        assert call("import-apply",{**body,"identity":{"uid_mode":"new"}})[0]==409
        assert call("import-apply",{**wrong,"preview_id":body["preview_id"]})[0]==409
        for _ in range(2):
            assert call("import-apply",body)[1]["history_repair"]
        from private_map_progress import points
        from utils.achievement_dates import group_dates
        with game.lock:
            assert points(pid,1)==439 and points(other_player,1)==0
            assert next(owned_pets(pid)).name=="雪球"
            assert db.get_players_info(pid,"level")[0] == 20
            assert pb.ItemDetail.FromString(db.get_item_detail(pid,5012011)).main_item.base_item.num==53
            assert group_dates(db.conn,pid,[60010012,60010013])=={60010012:history_stamp,60010013:history_stamp+86400}
        assert call("import-undo",auth)[0]==409
    print("PASS v1.5/v1.9 archive import, native equipment and appearance, home isolation and rollback, achievements and pets.")


def check_gateway(root,resources):
    from http.client import HTTPConnection
    import time
    from player_tls_channels import PlayerTlsChannels
    from test_native_player_gateway import certificates,gateway,ClearChannels
    base=root/"gateway-world";base.mkdir()
    cert=certificates(root)
    with world(base,resources) as (port,game),gateway(port,game.port,cert,[],base) as gw:
        channels=(PlayerTlsChannels(f"https://localhost:{gw}",str(cert/"ca.pem"),account_port=port,game_port=game.port)
                  if cert else ClearChannels(gw,port,game.port))
        def post(route,fields,*,declared=None):
            with channels.open(port) as sock:
                conn=HTTPConnection("localhost",gw,timeout=8);conn.sock=sock
                raw=json.dumps(fields).encode()
                path="/local/v1/accounts/"+route
                if declared is not None:
                    conn.putrequest("POST",path)
                    conn.putheader("Content-Length",str(declared))
                    conn.putheader("Content-Type","application/json")
                    conn.endheaders()
                else:conn.request("POST",path,raw,{"Content-Type":"application/json"})
                res=conn.getresponse();buf=res.read()
                return res.status,json.loads(buf) if buf else {}
        from save_import_data import project
        data=project(synthetic())
        assert post("import-preview",{},declared=2*1024*1024+1)[0]==413
        assert all(post(a,{},declared=2049)[0]==413 for a in ("import-apply","import-undo","login"))
        accounts=[]
        for suffix in ("a","b"):
            fields={"username":"gateway_import_"+suffix,"password":"example-private-pass","nickname":"import"+suffix}
            assert post("register",fields)==(428,{"error":"captcha_required"})
            status,receipt=request(port,"POST","/local/v1/accounts/register",fields)
            assert status==201
            accounts.append(receipt)
        a,b=({"import_ticket":v["import_ticket"]} for v in accounts)
        assert post("import-preview",{"import_ticket":accounts[1]["ticket"],"data":data})[0]==401
        # A JSON body above the ordinary account limit is accepted only on the preview route.
        data["stacks"].extend([[5012011,53]]*250)
        assert len(json.dumps(data).encode())>2048
        status,first=post("import-preview",{**a,"data":data})
        assert status==200 and first["eligible"]
        key={"preview_id":first["preview_id"]}
        assert post("import-apply",{**b,**key})[0]==409
        assert post("import-apply",{**a,**key})[0]==200
        _,second=post("import-preview",{**b,"data":data})
        with game.lock,db.conn:
            db.conn.execute("UPDATE private_import_preview SET expires=0 WHERE id=?",(second["preview_id"],))
            db.conn.execute("UPDATE private_import_tickets SET expires=0 WHERE slot=?",(accounts[1]["slot"],))
            prior=db.conn.execute("SELECT COUNT(*) FROM private_import_delta WHERE slot=?",(accounts[0]["slot"],)).fetchone()[0]
            assert prior>0
            game.next_import_cleanup=0
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            with game.lock:
                pending=db.conn.execute("SELECT COUNT(*) FROM private_import_preview WHERE id=?",(second["preview_id"],)).fetchone()[0]
            if not pending:break
            time.sleep(.05)
        assert not pending
        with game.lock:
            assert db.conn.execute("SELECT COUNT(*) FROM private_import_tickets WHERE slot=?",(accounts[1]["slot"],)).fetchone()[0]==0
            assert db.conn.execute("SELECT COUNT(*) FROM private_import_delta WHERE slot=?",(accounts[0]["slot"],)).fetchone()[0]==prior
            assert db.conn.execute("SELECT COUNT(*) FROM authority.realm_accounts").fetchone()[0]==2
        assert post("import-apply",{**b,"preview_id":second["preview_id"]})[0]==401
        assert post("import-apply",{**a,**key})[0]==200 and post("import-undo",a)[0]==200
        with closing(login(game.port,accounts[1]["ticket"])[0]):pass
    print("PASS: verified TLS, per-route limits, scoped account tickets and expiry cleanup." if cert else
          "PASS: gateway limits, ticket scope and cleanup; TLS certificate generation unavailable.")


def check_badge_tree(root,resources):
    from private_badge_config import NODE_REWARDS
    from save_import_data import project
    from test_game_realm import join
    fixture=synthetic()
    base=fixture["decoded"]["main"]["frames"][0]["decoded"]
    owner=base["player_id"]
    assert "badge_tree" not in project(fixture)
    tree={"status":1,"ability_badge_pages":[{"page":1,"active_box_ids":[31,3,31],"is_reward":True},
        {"page":1001,"active_box_ids":[3]},{"page":99999,"active_box_ids":[1]}],
        "ability_badge_achieves":[{"achieve_id":50101010,"count":1},{"achieve_id":50001000,"count":5},{"achieve_id":99999,"count":100}],
        "ability_badge_reward_achieve_ids":[50101010,99999,50101010]}
    fixture["decoded"]["tree"]={"name":"AbilityBadgeListRsp","frames":[{"ok":True,"decoded":tree},
        {"ok":True,"decoded":dict(tree,player_id=owner+1,ability_badge_pages=[{"page":1,"active_box_ids":[5]}])},
        {"ok":True,"decoded":{"status":{"v":2},"ability_badge_pages":[{"page":1,"active_box_ids":[8]}]}}]}
    data=project(fixture)
    data.pop("identity",None)
    assert data["badge_tree"]["pages"]==[[1,[3,31],True],[1001,[3],False],[99999,[1],False]]
    assert data["badge_tree"]["claimed"]==[99999,50101010]
    with world(root,resources) as (port,game):
        def action(name,body):return request(port,"POST","/local/v1/accounts/"+name,body)
        def register(i):
            status,account=action("register",{"username":"tree-save-"+i,"password":"synthetic-save-password","nickname":"星云"+i})
            assert status==201
            return account
        a,b=register("A"),register("B")
        auth={"import_ticket":a["import_ticket"]}
        def preview(payload):
            return action("import-preview",{**auth,"data":payload})
        invalid=deepcopy(data);invalid["badge_tree"]["pages"][0][1]=[True]
        assert preview(invalid)[0]==400
        def apply():
            status,v=preview(data)
            assert status==200 and v["eligible"] and "星云树节点" not in v["counts"] and v["counts"]["星云树已领奖页面"]==1
            assert v["counts"]["星云树已领成就"]==1 and v["counts"]["星云树成就进度"]==2
            form={**auth,"preview_id":v["preview_id"]}
            assert action("import-apply",form)[0]==200 and action("import-apply",form)[0]==200
        apply()
        assert action("import-undo",auth)[0]==200
        with game.lock,db.conn:
            pid=db.conn.execute("SELECT player_id FROM private_slots WHERE slot=?",(a["slot"],)).fetchone()[0]
            assert set(db.get_ability_tree(pid,1))==set(NODE_REWARDS[1])
            assert not db.conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system IN ('badge_page','badge_achieve')",(pid,)).fetchone()
            db.conn.execute("INSERT INTO claimed_rewards(player_id,system,key) VALUES(?,'badge_achieve','50101011')",(pid,))
        apply()
        assert action("import-undo",auth)[0]==200
        with game.lock:
            assert set(db.get_ability_tree(pid,1))==set(NODE_REWARDS[1])
            assert db.conn.execute("SELECT key FROM claimed_rewards WHERE player_id=? AND system='badge_achieve'",(pid,)).fetchall()==[("50101011",)]
        apply()
        for account in (a,b):
            with closing(login(game.port,account["ticket"])[0]) as sock:
                join(sock)
                listed=native_call(sock,"AbilityBadgeList")
                pages={p.page:p for p in listed.ability_badge_pages}
                assert {key:set(value.active_box_ids) for key,value in pages.items()} == {key:set(awards) for key,awards in NODE_REWARDS.items()}
                if account is a:
                    assert pages[1].is_reward and not pages[1001].is_reward
                    assert set(listed.ability_badge_reward_achieve_ids)=={50101010,50101011}
                    assert any(x.achieve_id==50101010 and x.count>=1 for x in listed.ability_badge_achieves)
                    assert native_call(sock,"AbilityBadgePageReward",page=1).status==pb.StatusCode_ABILITY_BADGE_PAGE_REWARDED
                    assert native_call(sock,"AbilityBadgeAchieveReward",achieve_ids=[50101010]).status==pb.StatusCode_ABILITY_BADGE_ACHIEVE_REWARDED
                else:
                    assert all(not p.is_reward for p in pages.values())
                    assert not listed.ability_badge_reward_achieve_ids
    print("PASS star-tree import: per-page national IDs, earned flags, role isolation, repeat, preservation and undo.")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--resources",required=True,type=Path)
    args=parser.parse_args()
    with TemporaryDirectory() as tmp:
        run(Path(tmp),args.resources)
        check_gateway(Path(tmp),args.resources)
        tree=Path(tmp)/'tree';tree.mkdir()
        check_badge_tree(tree,args.resources)
