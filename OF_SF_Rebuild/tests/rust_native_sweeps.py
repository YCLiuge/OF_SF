"""Exercise native sweep payments and paid/unpaid material-chest state across visits."""
def verify(a,uid,ask,sql):
    from test_game_realm import pb
    from test_native_gacha import call
    def stock(i,n):
        d=pb.ItemDetail();d.main_item.item_id=i;d.main_item.base_item.item_id=i;d.main_item.base_item.num=n
        raw=d.SerializeToString().hex()
        sql(f"INSERT INTO of_native_econ_items VALUES({uid},false,{i},decode('{raw}','hex')) ON CONFLICT(uid,instance,item_key) DO UPDATE SET payload=excluded.payload")
    def amt(i):
        raw=sql(f"SELECT encode(payload,'hex') FROM of_native_econ_inventory WHERE uid={uid} AND NOT instance AND item_key={i}")
        return pb.ItemDetail.FromString(bytes.fromhex(raw[0])).main_item.base_item.num if raw else 0
    sql(f"UPDATE of_native_players SET level=1,exp=0 WHERE uid={uid}")
    stock(10,120);stock(102,1);stock(108,2)
    ask(a,"PlayerLevelReward",level=1);ask(a,"PlayerLevelReward",220,level=2)
    ask(a,"ItemSweep",3,item_id=101,count=1,is_sweep=True)
    gold=amt(101)
    r=call(a,"ItemSweep",9001,item_id=101,count=360,is_sweep=True)
    assert r.status==1 and sum(x.main_item.base_item.num for x in r.rewards if x.main_item.item_id==1)==30
    assert call(a,"ItemSweep",9001,item_id=101,count=360,is_sweep=True)==r
    assert amt(101)==gold+360 and amt(10)==117
    ask(a,"ItemSweep",item_id=101,count=360);assert amt(102)==amt(108)==0
    ask(a,"ItemSweep",13,item_id=101,count=360);assert amt(101)==gold+720
    did=120201
    sql(f"UPDATE of_native_players SET level=80 WHERE uid={uid}")
    def generic(typ,*ns):return ask(a,typ,generic_msg_id=2,params=[{"int_value":n} for n in (did,*ns)])
    assert generic("GenericGameB").params[-1].int_value==1
    assert generic("GenericGameA",2).params[-1].int_value==2
    assert generic("GenericGameB").params[-1].int_value==2
    assert ask(a,"GenericGameB",generic_msg_id=6).params[0].int_value==1003
    stock(10,120);earned=call(a,"DungeonSweep",9002,dungeon_id=did)
    assert earned.status==1 and call(a,"DungeonSweep",9002,dungeon_id=did)==earned,earned
    assert amt(10)==60
    ask(a,"DungeonEnter",dungeon_id=did,char1=101001)
    ask(a,"DungeonSweep",302,dungeon_id=did)
    ask(a,"DungeonFinish")
    def open_box():return ask(a,"TreasureBoxOpen",treasure_box_index=0,loc_type=1)
    rolled=open_box();assert open_box()==rolled
    assert sum(i.main_item.base_item.num for i in rolled.items if i.main_item.item_id==1)==600
    assert amt(10)==60
    generic("GenericGameB",3)
    pick=call(a,"TreasureBoxPickup",9003,box_index=0,loc_type=1,pick_index=0)
    assert pick.status==1 and call(a,"TreasureBoxPickup",9003,box_index=0,loc_type=1,pick_index=0)==pick
    assert amt(10)==0 and len(open_box().items)==len(rolled.items)-1
    ask(a,"DungeonExit");ask(a,"DungeonEnter",dungeon_id=did,char1=101001)
    assert len(open_box().items)==len(rolled.items)-1
    ask(a,"TreasureBoxPickup",box_index=0,loc_type=1,pick_index=-1)
    ask(a,"DungeonRepeatEnter",char1=101001)
    fresh=open_box();assert sum(i.main_item.base_item.num for i in fresh.items if i.main_item.item_id==1)==900
    ask(a,"TreasureBoxPickup",13,box_index=0,loc_type=1,pick_index=-1);assert open_box()==fresh
    ask(a,"DungeonExit")
    armor=220201
    stock(10,60);ask(a,"DungeonEnter",dungeon_id=armor,char1=101001)
    ask(a,"DungeonFinish");preview=open_box()
    source=next(i for i in preview.items if i.main_item.HasField("armor"))
    size=ask(a,"TempPackSort").temp_pack.max_size
    assert source.main_item.armor.instance_id and size>0
    blockers=[]
    for slot in range(1,size+1):
        v=pb.ItemDetail.FromString(source.SerializeToString())
        v.pack_type=pb.ItemDetail.PackType_TempPack;v.main_item.temp_pack_index=slot;v.main_item.armor.instance_id=523000+slot
        blockers.append(f"({uid},{slot},decode('{v.SerializeToString().hex()}','hex'))")
    sql("INSERT INTO of_native_temp_pack VALUES "+",".join(blockers))
    ask(a,"TreasureBoxPickup",1410,box_index=0,loc_type=1,pick_index=-1)
    assert open_box()==preview and amt(10)==60
    sql(f"DELETE FROM of_native_temp_pack WHERE uid={uid}")
    ask(a,"TreasureBoxPickup",box_index=0,loc_type=1,pick_index=-1)
    assert amt(10)==30 and source.main_item.armor.instance_id in {v.armor.instance_id for v in ask(a,"TempPackSort").temp_pack.item_infos}
    ask(a,"DungeonExit")
    print("PASS native item/dungeon sweep, typed reward quantities, shared preference A/B, source payment split, paid partial chest across visits and failed debit rollback")
