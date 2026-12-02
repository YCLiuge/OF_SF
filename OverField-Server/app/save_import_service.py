"""Scoped, transactional personal save migration for a newly registered private-realm account."""
import hashlib
import json
import re
import secrets
import time

import save_import_identity as role_identity

TTL=600
TICKET=re.compile(r"ofi_[A-Za-z0-9_-]{43}\Z",re.ASCII)
PREVIEW=re.compile(r"ofv_[0-9a-f]{32}\Z",re.ASCII)
WARN="本服账号用于登录。可接续备份中的游戏 UID、角色名和已支持的个人进度。"
EQUIPMENT="装备在本服分配新实例。能匹配的穿戴预设将恢复，随机词条由本服生成。"
PRISTINE="请选择尚未进入游戏的新账号。已有游戏进度的角色不能导入。"
SEALED="进入游戏前可撤销；进入后将保留当前进度并关闭撤销。"
BLOBS={"characters":("character_id","character_blob"),"items":("item_id","item_detail_blob"),
       "items_s":("instance_id","item_detail_blob"),"quests":("quest_id","quest_blob"),
       "chapters":("chapter_id","chapter_blob"),"achieve":("achieve_id","achieve_blob")}


def error(status,code):
    from realm_accounts import AccountError
    raise AccountError(status,code)


def schema(conn):
    role_identity.schema(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS private_import_tickets(hash BLOB PRIMARY KEY,slot TEXT NOT NULL,expires INTEGER NOT NULL) WITHOUT ROWID")
    conn.execute("""CREATE TABLE IF NOT EXISTS private_gift_tickets(digest BLOB PRIMARY KEY,slot TEXT NOT NULL,
        expires INTEGER NOT NULL,request_id TEXT,shop INTEGER,grid INTEGER,pool INTEGER,epoch INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID""")
    for table in ("private_import_tickets","private_gift_tickets"):
        if "epoch" not in {r[1] for r in conn.execute("PRAGMA table_info("+table+")")}:
            conn.execute("ALTER TABLE "+table+" ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0")
    conn.execute("CREATE TABLE IF NOT EXISTS private_import_preview(slot TEXT PRIMARY KEY,id TEXT NOT NULL,plan TEXT NOT NULL,counts TEXT NOT NULL,expires INTEGER NOT NULL) WITHOUT ROWID")
    conn.execute("CREATE TABLE IF NOT EXISTS private_import_receipt(slot TEXT PRIMARY KEY,player INTEGER NOT NULL,id TEXT NOT NULL,counts TEXT NOT NULL,state TEXT NOT NULL,sealed INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID")
    conn.execute("CREATE TABLE IF NOT EXISTS private_import_delta(slot TEXT NOT NULL,kind TEXT NOT NULL,k INTEGER NOT NULL,prior BLOB,applied BLOB,PRIMARY KEY(slot,kind,k)) WITHOUT ROWID")

    conn.execute("CREATE INDEX IF NOT EXISTS private_import_ticket_expiry ON private_import_tickets(expires)")
    conn.execute("CREATE INDEX IF NOT EXISTS private_import_preview_expiry ON private_import_preview(expires)")


def cleanup_expired(conn):
    now=int(time.time())
    conn.execute("DELETE FROM private_import_tickets WHERE expires<=?",(now,))
    conn.execute("DELETE FROM private_import_preview WHERE expires<=?",(now,))


def seal_native_entry(conn,slot):
    updated=conn.execute("UPDATE private_import_receipt SET sealed=1 WHERE slot=? AND sealed=0",(slot,))
    # A native session can transfer some equipment away. Never restore its old inventory afterwards.
    if updated.rowcount:
        conn.execute("DELETE FROM private_import_delta WHERE slot=?",(slot,))
        role_identity.forget(conn,slot)


def snapshot(conn,pid):
    result={}
    life=conn.execute("SELECT life_blob FROM life_info WHERE player_id=?", (pid,)).fetchone()
    if life:result["life_info",0]=life[0]
    from save_import_quests import HISTORY
    for key,raw in conn.execute("SELECT k,v FROM player_kv WHERE player_id=? AND ns=?",(pid,HISTORY)):
        result[HISTORY,int(key)]=raw
    from save_import_field import snapshot as snapshot_field
    snapshot_field(conn,pid,result)
    from save_import_badges import snapshot as snapshot_badges
    snapshot_badges(conn,pid,result)
    from save_import_achievements import snapshot as snapshot_achievements
    snapshot_achievements(conn,pid,result)
    for table,(key,col) in BLOBS.items():
        for identifier,blob in conn.execute(f"SELECT {key},{col} FROM {table} WHERE player_id=?",(pid,)):
            result[table,identifier]=blob
    for table,sql in (("level","SELECT level,exp,world_level,character_id FROM players WHERE player_id=?"),
                      ("highest_world_level","SELECT v FROM player_kv WHERE player_id=? AND ns='world_level' AND k='highest'"),
                      ("head","SELECT head FROM players WHERE player_id=?"),
                      ("profile_birthday","SELECT birthday,is_hide_birthday FROM players WHERE player_id=?"),
                      ("profile_sign","SELECT sign,coalesce(hide_value,0)&2 FROM players WHERE player_id=?"),
                      ("profile_appearance","SELECT avatar_frame,pendant,phone_background,team_leader_badge FROM players WHERE player_id=?"),
                      ("phone_case","SELECT v FROM player_kv WHERE player_id=? AND ns='player' AND k='phone_case'"),
                      ("pet_equipped","SELECT pet_instance_id FROM players WHERE player_id=?"),
                      ("pet_capacity","SELECT v FROM player_kv WHERE player_id=? AND ns='pet_bag' AND k='capacity'"),
                      ("location","SELECT scene,channel FROM private_locations WHERE player_id=?"),
                      ("intro","SELECT v FROM player_kv WHERE player_id=? AND ns='profile' AND k='bottle_intro'")):
        value=conn.execute(sql,(pid,)).fetchone()
        if value is not None:result[table,0]=json.dumps(value)
    for scene,kind,total in conn.execute("SELECT place,kind,total FROM field_gather_counts WHERE player=? AND scope=0",(pid,)):
        result["gather_total",scene*8+kind]=json.dumps(total)
    for scene,pos,rot in conn.execute("SELECT scene,pos,rot FROM private_poses WHERE player_id=?",(pid,)):
        result["pose",scene]=len(pos).to_bytes(4,"big")+pos+rot
    area=conn.execute("SELECT area_blob FROM areas WHERE player_id=? AND scene_id=100 AND area_id=101",(pid,)).fetchone()
    if area:result["bottle_device",101]=area[0]
    for channel, fid, blob in conn.execute("SELECT channel_id,furniture_id,furniture_detail_blob FROM furnitures WHERE scene_id=9999 AND player_id=?", (pid,)):
        result[f"furniture:{channel}", fid] = blob
    result["team",0]=conn.execute("SELECT team FROM players WHERE player_id=?",(pid,)).fetchone()[0]
    return result


def normalized_level_entry(value):
    if value is None:
        return None
    from private_world_levels import tiers
    parts = json.loads(value)
    world = min(max(tiers()), max(0, parts[2] or 0))
    if parts[2] == world:
        return value
    parts[2] = world
    return json.dumps(parts)


def restore_prior(conn,pid,table,key,value):
    from save_import_quests import HISTORY
    if table == "highest_world_level":
        if value is None:
            conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns='world_level' AND k='highest'", (pid,))
        else:
            conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'world_level','highest',?)", (pid, *json.loads(value)))
        return
    if table=="life_info" and key==0:
        conn.execute("UPDATE life_info SET life_blob=? WHERE player_id=?", (value,pid))
        return
    if table==HISTORY:
        if value is None:
            conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns=? AND k=?",(pid,HISTORY,str(key)))
        else:
            conn.execute("INSERT OR REPLACE INTO player_kv(player_id,ns,k,v) VALUES(?,?,?,?)",(pid,HISTORY,str(key),value))
        return
    if table.startswith("field_"):
        from save_import_field import undo
        return undo(conn,pid,table,key,value)
    if table in ("badge_nodes","badge_page","badge_achieve"):
        from save_import_badges import undo
        return undo(conn,pid,table,key,value)
    if table in ("achieve_finish", "achieve_first_observed", "achieve_one", "achieve_group"):
        from save_import_achievements import undo
        return undo(conn,pid,table,key,value)
    if table=="pet_capacity":
        if value is None:
            conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns='pet_bag' AND k='capacity'",(pid,))
        else:
            conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'pet_bag','capacity',?)",(pid,*json.loads(value)))
        return
    if table=="phone_case":
        if value is None:
            conn.execute("DELETE FROM player_kv WHERE player_id=? AND ns='player' AND k='phone_case'",(pid,))
        else:
            conn.execute("INSERT OR REPLACE INTO player_kv VALUES(?,'player','phone_case',?)",(pid,*json.loads(value)))
        return
    if table=="gather_total":
        scene,kind=divmod(key,8)
        if value is None:
            conn.execute("DELETE FROM field_gather_counts WHERE player=? AND scope=0 AND place=? AND kind=?",(pid,scene,kind))
        else:
            conn.execute("UPDATE field_gather_counts SET total=? WHERE player=? AND scope=0 AND place=? AND kind=?",
                         (json.loads(value),pid,scene,kind))
        return
    if table=="pose":
        if value is None:
            conn.execute("DELETE FROM private_poses WHERE player_id=? AND scene=?",(pid,key))
        else:
            cut=4+int.from_bytes(value[:4],"big")
            conn.execute("INSERT OR REPLACE INTO private_poses VALUES(?,?,?,?)",(pid,key,value[4:cut],value[cut:]))
        return
    if table=="bottle_device" and key==101:
        if value is None:conn.execute("DELETE FROM areas WHERE player_id=? AND scene_id=100 AND area_id=101",(pid,))
        else:conn.execute("INSERT OR REPLACE INTO areas(player_id,scene_id,area_id,area_blob) VALUES(?,100,101,?)",(pid,value))
        return
    if table in BLOBS:
        identifier,col=BLOBS[table]
        if value is None:
            conn.execute(f"DELETE FROM {table} WHERE player_id=? AND {identifier}=?",(pid,key))
        else:
            conn.execute(f"INSERT OR REPLACE INTO {table}(player_id,{identifier},{col}) VALUES(?,?,?)",(pid,key,value))
        return
    if table.startswith("furniture:"):
        channel = int(table.partition(":")[2])
        if value is None:
            conn.execute("DELETE FROM furnitures WHERE scene_id=9999 AND channel_id=? AND player_id=? AND furniture_id=?",(channel,pid,key))
        else:
            conn.execute("INSERT OR REPLACE INTO furnitures VALUES(?,?,?,?,?)",(9999,channel,pid,key,value))
        return
    if table=="team":
        conn.execute("UPDATE players SET team=? WHERE player_id=?",(value,pid))
        return
    values=json.loads(value)
    if table=="level":conn.execute("UPDATE players SET level=?,exp=?,world_level=?,character_id=? WHERE player_id=?",(*values,pid))
    elif table=="profile_birthday":conn.execute("UPDATE players SET birthday=?,is_hide_birthday=? WHERE player_id=?",(*values,pid))
    elif table=="profile_sign":conn.execute("UPDATE players SET sign=?,hide_value=(coalesce(hide_value,0)&~2)|? WHERE player_id=?",(*values,pid))
    elif table=="profile_appearance":conn.execute("UPDATE players SET avatar_frame=?,pendant=?,phone_background=?,team_leader_badge=? WHERE player_id=?",(*values,pid))
    elif table=="head":conn.execute("UPDATE players SET head=? WHERE player_id=?",(*values,pid))
    elif table=="pet_equipped":conn.execute("UPDATE players SET pet_instance_id=? WHERE player_id=?",(*values,pid))
    elif table=="location":conn.execute("UPDATE private_locations SET scene=?,channel=? WHERE player_id=?",(*values,pid))
    elif table=="intro":conn.execute("UPDATE player_kv SET v=? WHERE player_id=? AND ns='profile' AND k='bottle_intro'",(*values,pid))
    else:raise ValueError("invalid import journal")


def eligible(conn,slot):
    if not conn.execute("SELECT 1 FROM private_slots WHERE slot=?",(slot,)).fetchone():return True
    return bool(conn.execute("SELECT 1 FROM private_import_receipt WHERE slot=? AND state='undone' AND sealed=0",(slot,)).fetchone())


def _repair_target(conn, slot, uid):
    row = conn.execute("""SELECT s.player_id FROM private_import_receipt p
        JOIN private_slots s ON s.slot=p.slot AND s.player_id=p.player
        JOIN realm_public_uids u ON u.player_id=s.player_id
        WHERE p.slot=? AND p.state='applied' AND p.sealed=1 AND u.uid=?""",
        (slot, uid)).fetchone()
    return row[0] if row else None


def _history_repair(plan, counts, uid):
    from utils.achievement_dates import definitions
    targets, _ = definitions()
    records = [entry for entry in plan["achievements"] if entry[0] in targets]
    limited = {key: plan[key] for key in ("map_history", "achievement_book") if key in plan}
    limited.update(achievements=records, history_repair_uid=uid)
    report = {key: counts[key] for key in ("地图探索进度", "地图已发现点位", "成就获得日期") if key in counts}
    history = limited.get("achievement_book", {})
    report["成就进度记录"] = len(records)
    report["成就领奖记录"] = len(history.get("individual", ())) + len(history.get("groups", ()))
    return limited, report


class ImportService:
    def __init__(self):
        self.game=None

    def issue(self,slot,login_ticket):
        from realm_accounts import issue_epoch
        from utils import db
        game=self.game
        if not game:return {}
        ticket="ofi_"+secrets.token_urlsafe(32)
        now=int(time.time())
        with game.lock:
            if game.closing.is_set() or db.conn is None:return {}
            with db.conn:
                epoch=issue_epoch(db.conn,slot,login_ticket)
                db.conn.execute("INSERT INTO private_import_tickets(hash,slot,expires,epoch) VALUES(?,?,?,?)",(hashlib.sha256(ticket.encode()).digest(),slot,now+TTL,epoch))
        return {"import_ticket":ticket,"import_expires_in":TTL}

    def request(self,action,body):
        from utils import db
        from save_import_gameplay import validate,restore
        required={"import-preview":{"data"},"import-apply":{"preview_id"},"import-undo":set()}
        if action not in required or type(body) is not dict:error(400,"invalid_request")
        keys=set(body)
        if action=="import-apply":keys.discard("identity")
        if keys!=required[action]|{"import_ticket"}:error(400,"invalid_request")
        ticket=body["import_ticket"]
        if not isinstance(ticket,str) or not TICKET.fullmatch(ticket):error(401,"import_login_required")
        hash_key=hashlib.sha256(ticket.encode()).digest()
        game=self.game
        if not game:error(503,"import_service_unavailable")
        def authorized():
            if game.closing.is_set() or db.conn is None:error(503,"import_service_unavailable")
            account=db.conn.execute("""SELECT t.slot,p.nickname FROM private_import_tickets t
                     JOIN authority.realm_accounts a ON a.slot=t.slot JOIN authority.profiles p ON p.slot=a.slot
                     LEFT JOIN authority.realm_password_epochs e ON e.slot=t.slot
                     WHERE t.hash=? AND t.expires>? AND t.epoch=coalesce(e.epoch,0)""",(hash_key,int(time.time()))).fetchone()
            if not account:error(401,"import_login_required")
            return account
        if action=="import-preview":
            with game.lock:authorized()
            try:
                if type(body["data"]) is not dict:raise ValueError("invalid import data")
                projected=dict(body["data"])
                source=role_identity.source_from_client(projected.pop("identity",{}))
                plan,counts=validate(projected, entitlements=game.entitlements)
                if source:plan["identity"]=source
            except (ValueError,TypeError,KeyError):error(400,"invalid_import_data")
        with game.lock:
            slot,name=authorized()
            conn=db.conn
            with (conn if action=="import-preview" else role_identity.transaction(conn)):
                if action=="import-preview":
                    ready=eligible(conn,slot) and slot not in game.active
                    uid = source.get("uid")
                    repair = bool(not ready and uid and slot not in game.active
                                  and ("map_history" in plan or "achievements_observed_at" in plan)
                                  and _repair_target(conn, slot, uid))
                    if repair:
                        plan, counts = _history_repair(plan, counts, uid)
                        if not any(counts.values()):
                            error(400, "invalid_import_data")
                    key="ofv_"+secrets.token_hex(16)
                    if repair:
                        warnings = ["补录将合并成就和地图探索记录。此角色的其他游戏进度会继续沿用。",
                                    "原备份中的成就日期优先采用。其余已确认完成的成就记录首次确认日期。"]
                    else:
                        warnings=[WARN,SEALED]
                        from save_import_location import summary as resume_summary
                        warnings.append(resume_summary(plan))
                        if counts.get("缺少可用明细的宠物"):
                            warnings.append(f"备份记录共 {plan['pets']['total']} 只宠物，有可恢复明细 {counts['可恢复宠物']} 只。")
                        if plan["gear"]:warnings.append(EQUIPMENT)
                        if not ready:warnings.append(PRISTINE)
                    conn.execute("DELETE FROM private_import_preview WHERE slot=?",(slot,))
                    if ready or repair:
                        serialized=json.dumps(plan,separators=(",",":"))
                        conn.execute("INSERT INTO private_import_preview VALUES(?,?,?,?,?)",(slot,key,serialized,json.dumps(counts),int(time.time())+TTL))
                    if repair:
                        return {"ok":True,"preview_id":key,"eligible":True,"history_repair":True,
                                "counts":counts,"warnings":warnings}
                    return {"ok":True,"preview_id":key,"eligible":ready,"counts":counts,"warnings":warnings,
                            "identity":role_identity.preview(conn,slot,source)}
                receipt=conn.execute("SELECT player,id,counts,state,sealed FROM private_import_receipt WHERE slot=?",(slot,)).fetchone()
                if action=="import-apply":
                    key=body["preview_id"]
                    if not isinstance(key,str) or not PREVIEW.fullmatch(key):error(400,"invalid_preview_id")
                    selected=role_identity.choices(body.get("identity",{}))
                    if receipt and receipt[1]==key and receipt[3]=="applied":
                        return {"ok":True,"counts":json.loads(receipt[2]),"identity":role_identity.display(conn,slot,receipt[0])}
                    saved=conn.execute("SELECT plan,counts FROM private_import_preview WHERE slot=? AND id=? AND expires>?",(slot,key,int(time.time()))).fetchone()
                    plan = json.loads(saved[0]) if saved else {}
                    if uid := plan.get("history_repair_uid"):
                        pid = _repair_target(conn, slot, uid)
                        if not pid or selected:
                            error(409, "import_character_has_progress")
                        if not plan.get("history_repair_applied"):
                            if slot in game.active:error(409,"import_player_online")
                            from save_import_achievements import repair
                            repair(pid, plan)
                            conn.execute("UPDATE private_import_preview SET plan=? WHERE slot=? AND id=?",
                                         (json.dumps({"history_repair_uid":uid,"history_repair_applied":True}),slot,key))
                        return {"ok":True,"counts":json.loads(saved[1]),"history_repair":True,
                                "identity":role_identity.display(conn,slot,pid)}
                    if slot in game.active:error(409,"import_player_online")
                    if not saved:error(409,"import_preview_expired")
                    if not eligible(conn,slot):error(409,"import_character_has_progress")
                    row=conn.execute("SELECT player_id FROM private_slots WHERE slot=?",(slot,)).fetchone()
                    pid,_=game._prepare_role(slot,name,row)
                    before=snapshot(conn,pid)
                    final_identity=role_identity.apply(conn,slot,pid,plan.pop("identity",{}),selected)
                    restore(pid, plan, home_channel=final_identity["uid"])
                    after=snapshot(conn,pid)
                    changes=[(slot,kind,ident,before.get((kind,ident)),after.get((kind,ident)))
                             for kind,ident in before.keys()|after.keys() if before.get((kind,ident))!=after.get((kind,ident))]
                    conn.execute("DELETE FROM private_import_delta WHERE slot=?",(slot,))
                    conn.executemany("INSERT INTO private_import_delta VALUES(?,?,?,?,?)",changes)
                    conn.execute("INSERT OR REPLACE INTO private_import_receipt VALUES(?,?,?,?,'applied',0)",(slot,pid,key,saved[1]))
                    conn.execute("DELETE FROM private_import_preview WHERE slot=?",(slot,))
                    return {"ok":True,"counts":json.loads(saved[1]),"identity":final_identity}
                if not receipt:error(409,"no_import_to_undo")
                if receipt[3]=="undone":return {"ok":True,"counts":json.loads(receipt[2]),"identity":role_identity.display(conn,slot,receipt[0])}
                if slot in game.active:error(409,"import_player_online")
                if receipt[4]:error(409,"import_progress_changed")
                pid=receipt[0]
                current=snapshot(conn,pid)
                changes=conn.execute("SELECT kind,k,prior,applied FROM private_import_delta WHERE slot=?",(slot,)).fetchall()
                # An earlier import journal can predate the permanent star-tree grant.
                from private_entitlements import TREE_VERSION
                if conn.execute("SELECT 1 FROM claimed_rewards WHERE player_id=? AND system='private_entitlements' AND key=?",
                                (pid,TREE_VERSION)).fetchone():
                    changes=[entry for entry in changes if entry[0]!="badge_nodes"]
                # Unsealed journals written by the older server can still contain the old maximum.
                changes=[(kind,key,normalized_level_entry(prior),normalized_level_entry(applied)) if kind=="level"
                         else (kind,key,prior,applied) for kind,key,prior,applied in changes]
                if any(current.get((kind,key))!=applied for kind,key,_,applied in changes):error(409,"import_progress_changed")
                for kind,key,prior,_ in changes:restore_prior(conn,pid,kind,key,prior)
                # Historical imports can predate permanent collection grants.
                from private_entitlements import fill_collection
                restored_items={key for kind,key,_,_ in changes if kind=="items"}
                for collection in (game.entitlements.head_stickers, game.entitlements.phone_items, game.entitlements.appearance_items):
                    if not restored_items.isdisjoint(collection):
                        fill_collection(conn,pid,collection)
                final_identity=role_identity.undo(conn,slot,pid)
                if any(kind.startswith("furniture:") for kind, _, _, _ in changes):
                    from private_channels import tally
                    tally(pid, channel=final_identity["uid"])
                conn.execute("UPDATE private_import_receipt SET state='undone' WHERE slot=?",(slot,))
                conn.execute("DELETE FROM private_import_delta WHERE slot=?",(slot,))
                return {"ok":True,"counts":json.loads(receipt[2]),"identity":final_identity}
