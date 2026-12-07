use super::{actions, Fault};
use crate::{economy, network, proto as pb};
use pb::item_info::Item;
use prost::Message;
use serde_json::{json, Value};
use sqlx::{PgPool, Row};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};

type Reward = (u32, String, String, u32, u32);
// Sorted from the original realm_reward_catalog.catalog(), including the original
// localized operator labels, groups, per-channel eligibility and per-item limits.
static REWARDS: LazyLock<Vec<Reward>> = LazyLock::new(|| {
    serde_json::from_str(include_str!("../../content/manager-rewards.json"))
        .expect("invalid bundled reward catalogue")
});
pub(super) fn lookup(id: u32) -> Option<&'static Reward> {
    REWARDS
        .binary_search_by_key(&id, |r| r.0)
        .ok()
        .map(|i| &REWARDS[i])
}

pub(super) async fn change(db: &PgPool, actor: &str, op: &str, v: &Value) -> Result<Value, Fault> {
    let deletion = op == "accounts.delete";
    actions::only(
        v,
        if deletion {
            &["username", "account_ref", "confirm_username"]
        } else {
            &["account_ref", "nickname", "level", "world_level"]
        },
    )?;
    let slot = actions::text(v, "account_ref", 64)?;
    let selection: Option<(i64, String)> =
        sqlx::query_as("SELECT uid,username FROM of_native_players WHERE slot=$1")
            .bind(slot)
            .fetch_optional(db)
            .await?;
    let (uid, user) = selection.ok_or(Fault(404, "not_found"))?;
    let nickname = v
        .get("nickname")
        .map(|s| s.as_str().map(str::trim).ok_or(Fault::bad()))
        .transpose()?;
    let key = nickname
        .map(crate::accounts::name_key)
        .transpose()
        .map_err(|_| Fault::bad())?;
    let integer = |key: &str, min: i64, max: i64| {
        v.get(key)
            .map(|x| {
                x.as_i64()
                    .filter(|n| (min..=max).contains(n))
                    .map(|n| n as i32)
                    .ok_or(Fault::bad())
            })
            .transpose()
    };
    let level = integer("level", 1, 100)?;
    let world = integer("world_level", 0, 5)?;
    if deletion {
        if actions::text(v, "username", 40)? != user
            || actions::text(v, "confirm_username", 40)? != user
        {
            return Err(Fault(409, "confirmation_mismatch"));
        }
    } else if nickname.is_none() && level.is_none() && world.is_none() {
        return Err(Fault::bad());
    }
    let gate = network::acquire_owner(uid as u32)
        .await
        .map_err(|_| Fault(409, "state_busy"))?;
    let mut tx = db.begin().await?;
    let namespace=if deletion{"SELECT pg_advisory_xact_lock(0,3951)"}else{"SELECT pg_advisory_xact_lock_shared(0,3951)"};
    sqlx::query(namespace).execute(&mut *tx).await?;
    let locked:Option<(i64,i64)>=sqlx::query_as("SELECT epoch,last_join FROM of_native_players WHERE uid=$1 AND slot=$2 AND username=$3 FOR UPDATE")
        .bind(uid).bind(slot).bind(&user).fetch_optional(&mut *tx).await?;
    let (epoch, joined) = locked.ok_or(Fault(409, "config_changed"))?;
    let public_uid=crate::identities::public(uid as u32);
    if deletion {
        // The original keeps operator audit records independently of the selected account.
        sqlx::query("DELETE FROM of_native_players WHERE uid=$1")
            .bind(uid)
            .execute(&mut *tx)
            .await?;
    } else {
        if joined == 0 && (level.is_some() || world.is_some()) {
            return Err(Fault::bad());
        }
        let result=sqlx::query("UPDATE of_native_players SET name=coalesce($2,name),name_key=coalesce($3,name_key),level=coalesce($4,level),
            world_selected=coalesce($5,world_selected),world_highest=greatest(world_highest,coalesce($5,0)),reservation_epoch=greatest(epoch,reservation_epoch)+1
            WHERE uid=$1").bind(uid).bind(nickname).bind(key).bind(level).bind(world).execute(&mut *tx).await;
        if result
            .as_ref()
            .err()
            .and_then(|e| e.as_database_error())
            .is_some_and(|e| e.is_unique_violation())
        {
            return Err(Fault(409, "nickname_taken"));
        }
        result?;
        sqlx::query("DELETE FROM of_native_tickets WHERE uid=$1")
            .bind(uid)
            .execute(&mut *tx)
            .await?;
    }
    actions::audit(
        &mut tx,
        actor,
        op,
        Some(uid),
        if deletion { "deleted" } else { "changed" },
        "",
    )
    .await?;
    if deletion{crate::identities::commit(db,tx).await?;}else{tx.commit().await?;}
    let kicked = network::kick_through(uid as u32, epoch);
    drop(gate);
    if deletion {
        return Ok(
            json!({"deleted":true,"username":user,"account_ref":slot,"uid":public_uid,"had_character":joined!=0,"kicked_online":kicked}),
        );
    }
    let mut answer = detail(db, slot).await?;
    answer["kicked_online"] = json!(kicked);
    Ok(answer)
}
fn label(id: u32) -> String {
    lookup(id)
        .map(|r| r.1.clone())
        .unwrap_or_else(|| format!("物品 #{id}"))
}
pub(super) async fn mutate(db: &PgPool, actor: &str, v: &Value) -> Result<Value, Fault> {
    let action = actions::text(v, "action", 24)?;
    let allowed: &[&str] = match action {
        "grant" => &["account_ref", "action", "items"],
        "set_count" => &["account_ref", "action", "item_id", "count"],
        "remove_item" => &["account_ref", "action", "item_id"],
        "remove_instance" => &["account_ref", "action", "instance_id"],
        _ => return Err(Fault::bad()),
    };
    actions::only(v, allowed)?;
    let slot = actions::text(v, "account_ref", 64)?;
    let uid: i64 = sqlx::query_scalar("SELECT uid FROM of_native_players WHERE slot=$1")
        .bind(slot)
        .fetch_optional(db)
        .await?
        .ok_or(Fault(404, "not_found"))?;
    let _owner = network::acquire_owner(uid as u32)
        .await
        .map_err(|_| Fault(409, "state_busy"))?;
    let mut tx = db.begin().await?;
    let (epoch, joined): (i64, i64) = sqlx::query_as(
        "SELECT epoch,last_join FROM of_native_players WHERE uid=$1 AND slot=$2 FOR UPDATE",
    )
    .bind(uid)
    .bind(slot)
    .fetch_optional(&mut *tx)
    .await?
    .ok_or(Fault(404, "not_found"))?;
    if joined == 0 {
        return Err(Fault(409, "character_not_created"));
    }
    let id = |name: &str| {
        v[name]
            .as_u64()
            .and_then(|n| u32::try_from(n).ok())
            .filter(|n| *n > 0)
            .ok_or(Fault::bad())
    };
    let mut frames = vec![];
    if action == "grant" {
        let items = super::codes::amounts(&json!({"rewards":v["items"]}), true)?;
        if items.is_empty() {
            return Err(Fault::bad());
        }
        let (_awards, changes) =
            economy::admin_rewards(&mut tx, uid, &items.into_iter().collect::<Vec<_>>())
                .await?
                .map_err(|code| {
                    if code == 1812 {
                        Fault(409, "pet_warehouse_full")
                    } else {
                        Fault(400, "unsupported_grant")
                    }
                })?;
        frames = changes;
    } else if action == "remove_instance" {
        if !economy::admin::remove(&mut tx, uid, id("instance_id")?, true).await? {
            return Err(Fault(404, "instance_not_found"));
        }
    } else {
        let count = if action == "remove_item" {
            0
        } else {
            v["count"]
                .as_i64()
                .filter(|n| (0..=2_000_000_000).contains(n))
                .ok_or(Fault::bad())?
        };
        if !economy::admin::set(&mut tx, uid, id("item_id")?, count).await? {
            return Err(Fault::bad());
        }
    }
    actions::audit(
        &mut tx,
        actor,
        "accounts.items.mutate",
        Some(uid),
        "ok",
        &v.to_string(),
    )
    .await?;
    tx.commit().await?;
    let (kicked, delivered) = if action == "grant" {
        let live = network::current_peer(uid as u32).filter(|p| p.player.epoch == epoch);
        (
            false,
            live.is_some_and(|p| {
                frames
                    .into_iter()
                    .all(|(id, seq, data)| p.send(id, seq, data.into()).is_ok())
            }),
        )
    } else {
        (network::kick_through(uid as u32, epoch), false)
    };
    Ok(json!({"ok":true,"action":action,"kicked_online":kicked,"delivered_live":delivered}))
}
pub(super) fn rewards(v: &Value) -> Result<Value, Fault> {
    actions::only(v, &["channel", "group", "query", "offset"])?;
    let channel = actions::text(v, "channel", 10)?;
    if !matches!(channel, "codes" | "mail") {
        return Err(Fault::bad());
    }
    let query = v["query"].as_str().unwrap_or("").trim().to_lowercase();
    let group = v["group"].as_str().unwrap_or("");
    let offset = v
        .get("offset")
        .map_or(Some(0), Value::as_i64)
        .filter(|n| (0..=1000000).contains(n))
        .ok_or(Fault::bad())? as usize;
    if query.len() > 512 || group.len() > 128 {
        return Err(Fault::bad());
    }
    let mut groups = BTreeSet::new();
    let mut total = 0;
    let mut items = Vec::new();
    let num = !query.is_empty() && query.bytes().all(|b| b.is_ascii_digit());
    for (id, name, category, mail, codes) in REWARDS.iter() {
        let max = if channel == "codes" { codes } else { mail };
        if *max == 0 {
            continue;
        }
        groups.insert(category);
        if !group.is_empty() && group != category
            || (if num {
                id.to_string() != query
            } else {
                !name.to_lowercase().contains(&query)
            })
        {
            continue;
        }
        if total >= offset && items.len() < 24 {
            items.push(json!({"id":id,"name":name,"group":category,"maximum":max}))
        }
        total += 1;
    }
    Ok(json!({"items":items,"groups":groups,"total":total,"page_size":24}))
}
pub(super) async fn detail(db: &PgPool, slot: &str) -> Result<Value, Fault> {
    let row=sqlx::query("SELECT p.uid,coalesce(p.public_label,p.uid) AS public_uid,coalesce(p.source_local_uid,p.uid) AS source_uid,p.username,p.name,p.level,p.exp,p.sex,p.birthday,p.sign,p.registered_at,p.last_join,p.password_version,p.world_selected,
        CASE WHEN p.world_selected IS NULL THEN p.main_snapshot END AS world_source,
        coalesce(h.likes,0) AS likes, EXISTS(SELECT FROM of_native_gm WHERE uid=p.uid) AS gm
        FROM of_native_players p LEFT JOIN of_native_homes h USING(uid) WHERE slot=$1").bind(slot).fetch_optional(db).await?.ok_or(Fault(404,"not_found"))?;
    let uid: i64 = row.get("uid");
    let joined: i64 = row.get("last_join");
    let world = row
        .get::<Option<i32>, _>("world_selected")
        .map(|v| v as u32)
        .unwrap_or_else(|| {
            let snapshot = row.get::<Option<Vec<u8>>, _>("world_source");
            let bytes = snapshot
                .as_deref()
                .unwrap_or(include_bytes!("../../content/starter-main.pb"));
            pb::PlayerMainDataRsp::decode(bytes)
                .ok()
                .map_or(0, |p| p.world_level)
        });
    let account = json!({"username":row.get::<String,_>("username"),"account_ref":slot,"password_version":row.get::<i64,_>("password_version"),
        "uid":row.get::<i64,_>("public_uid"),"player_id":row.get::<i64,_>("source_uid"),"nickname":row.get::<String,_>("name"),"is_online":network::online(uid as u32),"has_character":joined!=0,
        "level":row.get::<i32,_>("level"),"exp":row.get::<i64,_>("exp"),"world_level":world,"sex":row.get::<i32,_>("sex"),
        "birthday":row.get::<String,_>("birthday"),"sign":row.get::<String,_>("sign"),"garden_likes":row.get::<i64,_>("likes"),
        "create_time":row.get::<i64,_>("registered_at"),"last_login_time":joined,"last_active_time":joined,"is_gm":row.get::<bool,_>("gm")});
    let mut bag = Vec::new();
    let mut counts = BTreeMap::new();
    let mut instances = Vec::new();
    let mut instance_counts: BTreeMap<&str, usize> =
        ["weapon", "armor", "poster", "pet", "treasure", "other"]
            .into_iter()
            .map(|k| (k, 0))
            .collect();
    let mut characters = Vec::new();
    if joined != 0 {
        for item in economy::inventory(db, uid).await? {
            let Some(info) = item.main_item else { continue };
            let id = info.item_id;
            let model = lookup(id);
            let (kind, count, inst, level, strength, star, wearer, locked) = match info.item {
                Some(Item::BaseItem(base)) => ("base_item", base.num, 0, 0, 0, 0, 0, false),
                Some(Item::Weapon(x)) => (
                    "weapon",
                    1,
                    x.instance_id,
                    x.level,
                    x.strength_level,
                    x.star,
                    x.wearer_id,
                    x.is_lock,
                ),
                Some(Item::Armor(x)) => (
                    "armor",
                    1,
                    x.instance_id,
                    x.level,
                    x.strength_level,
                    0,
                    x.wearer_id,
                    x.is_lock,
                ),
                Some(Item::Poster(x)) => {
                    ("poster", 1, x.instance_id, 0, 0, x.star, x.wearer_id, false)
                }
                Some(Item::Pet(x)) => ("pet", 1, x.instance_id, x.level, 0, x.star, 0, false),
                Some(Item::Treasure(x)) => ("treasure", 1, x.instance_id, 0, 0, 0, 0, false),
                Some(Item::Character(_)) => ("character", 1, 0, 0, 0, 0, 0, false),
                Some(Item::Outfit(_)) => ("outfit", 1, 0, 0, 0, 0, 0, false),
                Some(Item::Inscription(_)) => ("inscription", 1, 0, 0, 0, 0, 0, false),
                None => continue,
            };
            let name = label(id);
            let group = model.map_or("其他", |r| r.2.as_str());
            if inst != 0 {
                *instance_counts.get_mut(kind).unwrap() += 1;
                instances.push(json!({"instance_id":inst,"item_id":id,"name":name,"group":group,"kind":kind,
                    "level":level,"strength_level":strength,"star":star,"wearer_id":wearer,"is_lock":locked}));
            } else if count > 0 {
                counts.insert(id, count);
                bag.push(json!({"item_id":id,"name":name,"group":group,"kind":kind,"count":count,"editable":kind=="base_item"&&id!=1,
                    "maximum":model.map(|r|r.3).filter(|n|*n>0).unwrap_or(1000000000)}));
            }
        }
        instances.sort_by_key(|r| std::cmp::Reverse(r["instance_id"].as_u64()));
        instances.truncate(300);
        bag.sort_by_key(|r| r["item_id"].as_u64());
        for ch in economy::characters(db, uid).await? {
            characters.push(json!({"character_id":ch.character_id,"name":label(ch.character_id),"level":ch.level,"max_level":ch.max_level,"star":ch.star}));
        }
    }
    let currencies: Vec<_> = [101, 102, 103, 104, 105, 106, 107, 127, 128]
        .into_iter()
        .map(|id| json!({"item_id":id,"name":label(id),"count":counts.get(&id).unwrap_or(&0)}))
        .collect();
    Ok(
        json!({"account":account,"currencies":currencies,"bag_items":bag,"instance_items":instances,"instance_counts":instance_counts,"characters":characters}),
    )
}
