//! The four role panels requested by the original PC executable immediately after admission.
use super::*;
use anyhow::{Context, Result};
use serde_json::Value;
use std::{collections::BTreeMap, path::Path};

pub(super) struct Catalog {
    abilities: Vec<(u32, u32, u32)>, // manual item, ability id, highest level
    gallery: Vec<u32>,
    poster_item: HashMap<u32, u32>,
    tiers: Vec<(u32, Vec<Objective>)>,
}
struct Objective {
    id: u32,
    goal: u64,
    captain: bool,
}
fn val(row: &Value, key: &str) -> u32 {
    row[key]
        .as_u64()
        .and_then(|v| v.try_into().ok())
        .unwrap_or_default()
}
fn data(root: &Path, name: &str) -> Result<Value> {
    let bytes = std::fs::read(root.join("data").join(format!("{name}.json")))?;
    Ok(serde_json::from_slice(&bytes)?)
}
fn rows<'a>(data: &'a Value, key: &str) -> Result<&'a Vec<Value>> {
    data[key]["datas"]
        .as_array()
        .with_context(|| format!("missing {key} data rows"))
}
impl Catalog {
    pub(super) fn load(root: &Path) -> Result<Self> {
        let ability = data(root, "Ability")?;
        let abilities = rows(&ability, "ability")?
            .iter()
            .map(|r| {
                let ceiling = r["level_info"]
                    .as_array()
                    .context("ability levels")?
                    .iter()
                    .map(|l| val(l, "level"))
                    .max()
                    .context("empty ability")?;
                Ok((val(r, "need_item_i_d"), val(r, "i_d"), ceiling))
            })
            .collect::<Result<_>>()?;
        let poster = data(root, "Poster")?;
        let gallery = rows(&poster, "poster_illustration")?
            .iter()
            .filter(|r| r["is_show"].as_bool() == Some(true))
            .map(|r| val(r, "i_d"))
            .collect();
        let poster_item = rows(&poster, "poster")?
            .iter()
            .map(|r| (val(r, "item_i_d"), val(r, "illustration_i_d")))
            .collect();
        let level = data(root, "Level")?;
        let achieve = data(root, "Achieve")?;
        let rules: HashMap<_, _> = rows(&achieve, "achieve")?
            .iter()
            .map(|v| (val(v, "i_d"), v))
            .collect();
        let mut tiers = Vec::new();
        for tier in rows(&level, "world_level")? {
            let mut objectives = Vec::new();
            for a in tier["world_level_info"].as_array().into_iter().flatten() {
                let id = val(a, "achieve_i_d");
                if id == 0 {
                    continue;
                }
                let rule = rules
                    .get(&id)
                    .context("world objective has no achievement")?;
                objectives.push(Objective {
                    id,
                    goal: u64::from(val(rule, "count_param")),
                    captain: val(rule, "new_achieve_condition") == 36,
                });
            }
            tiers.push((val(tier, "level"), objectives));
        }
        tiers.sort_unstable_by_key(|(level, _)| *level);
        Ok(Self {
            abilities,
            gallery,
            poster_item,
            tiers,
        })
    }
    pub(super) async fn handle(&self, db: &PgPool, peer: &Peer, req: &Packet) -> io::Result<()> {
        self.reply(db, peer, req).await.map_err(io::Error::other)
    }
    async fn reply(&self, db: &PgPool, peer: &Peer, req: &Packet) -> Result<()> {
        let uid = i64::from(peer.player.uid);
        match req.msg_id {
            1611 => {
                pb::PlayerAbilityListReq::decode(req.body.clone())?;
                send(peer, 1612, req.packet_id, self.abilities(db, uid).await?)?;
            }
            1423 => {
                pb::PosterIllustrationListReq::decode(req.body.clone())?;
                send(peer, 1424, req.packet_id, self.gallery(db, uid).await?)?;
            }
            1523 => {
                pb::WorldLevelAchieveListReq::decode(req.body.clone())?;
                let mut conn = db.acquire().await?;
                send(peer, 1524, req.packet_id, self.world(&mut conn, uid).await?)?;
            }
            1525 | 1527 => {
                let unlock = req.msg_id == 1525;
                let tier = if unlock {
                    pb::UnlockWorldLevelReq::decode(req.body.clone())?.world_level
                } else {
                    pb::ChangeWorldLevelReq::decode(req.body.clone())?.world_level
                };
                let (status, world_level) = self.select_world(db, peer, tier, unlock).await?;
                if unlock {
                    send(
                        peer,
                        1526,
                        req.packet_id,
                        pb::UnlockWorldLevelRsp {
                            status,
                            world_level,
                        },
                    )?
                } else {
                    send(
                        peer,
                        1528,
                        req.packet_id,
                        pb::ChangeWorldLevelRsp {
                            status,
                            world_level,
                        },
                    )?
                }
            }
            _ => return Err(io::Error::new(io::ErrorKind::InvalidInput,"unsupported player panel").into()),
        }
        Ok(())
    }
    async fn abilities(&self, db: &PgPool, uid: i64) -> Result<pb::PlayerAbilityListRsp> {
        let mut tx = db.begin().await?;
        let raw: Option<Vec<u8>> =
            sqlx::query_scalar("SELECT abilities FROM of_native_panel_state WHERE uid=$1")
                .bind(uid)
                .fetch_optional(&mut *tx)
                .await?;
        let mut learned: BTreeMap<_, _> =
            pb::PlayerAbilityListRsp::decode(raw.as_deref().unwrap_or_default())?
                .ability_list
                .into_iter()
                .map(|v| (v.ability_id, v.level))
                .collect();
        let saved: Vec<(i64,i32)> =
            sqlx::query_as("SELECT ability,level FROM of_native_learned_abilities WHERE uid=$1")
                .bind(uid)
                .fetch_all(&mut *tx)
                .await?;
        for (id,level) in saved {
            let entry=learned.entry(id as u32).or_default();
            *entry=(*entry).max(level as u32);
        }
        let missing: HashMap<_, _> = self
            .abilities
            .iter()
            .filter(|(_, id, _)| !learned.contains_key(id))
            .map(|&(item, id, _)| (i64::from(item), id))
            .collect();
        if !missing.is_empty() {
            let manuals:Vec<(i64,Vec<u8>)>=sqlx::query_as("SELECT item_key,payload FROM of_native_econ_inventory WHERE uid=$1 AND NOT instance AND item_key=ANY($2)").bind(uid).bind(missing.keys().copied().collect::<Vec<_>>()).fetch_all(&mut *tx).await?;
            let mut newly_learned = Vec::new();
            for (key, raw) in manuals {
                if matches!(pb::ItemDetail::decode(raw.as_slice())?.main_item.and_then(|i|i.item),Some(pb::item_info::Item::BaseItem(b)) if b.num>0)
                {
                    let id = missing[&key];
                    learned.insert(id, 0);
                    newly_learned.push(i64::from(id));
                }
            }
            if !newly_learned.is_empty() {
                sqlx::query("INSERT INTO of_native_learned_abilities(uid,ability) SELECT $1,unnest($2::bigint[]) ON CONFLICT DO NOTHING").bind(uid).bind(newly_learned).execute(&mut *tx).await?;
            }
        }
        tx.commit().await?;
        let limits: HashMap<_, _> = self
            .abilities
            .iter()
            .map(|&(_, id, max)| (id, max))
            .collect();
        Ok(pb::PlayerAbilityListRsp {
            status: 1,
            ability_list: learned
                .into_iter()
                .filter(|(id, n)| limits.get(id).is_some_and(|max| n <= max))
                .map(|(ability_id, level)| pb::PlayerAbility { ability_id, level })
                .collect(),
        })
    }
    async fn gallery(&self, db: &PgPool, uid: i64) -> Result<pb::PosterIllustrationListRsp> {
        let raw: Option<Vec<u8>> =
            sqlx::query_scalar("SELECT gallery FROM of_native_panel_state WHERE uid=$1")
                .bind(uid)
                .fetch_optional(db)
                .await?;
        let mut states: HashMap<u32, i32> =
            pb::PosterIllustrationListRsp::decode(raw.as_deref().unwrap_or_default())?
                .poster_illustrations
                .into_iter()
                .map(|v| (v.poster_illustration_id, v.status))
                .collect();
        for id in economy::owned_item_ids(db, uid).await? {
            if let Some(&illustration) = self.poster_item.get(&id) {
                states
                    .entry(illustration)
                    .or_insert(pb::RewardStatus::NotReward as i32);
            }
        }
        let claimed:Vec<i64>=sqlx::query_scalar("SELECT key FROM of_native_goal_claims WHERE uid=$1 AND system='poster_illustration'")
            .bind(uid).fetch_all(db).await?;
        for id in claimed{states.insert(id as u32,pb::RewardStatus::Reward as i32);}
        Ok(pb::PosterIllustrationListRsp {
            status: 1,
            poster_illustrations: self
                .gallery
                .iter()
                .filter_map(|id| {
                    Some(pb::PosterIllustration {
                        poster_illustration_id: *id,
                        status: *states.get(id)?,
                    })
                })
                .collect(),
        })
    }
    async fn select_world(
        &self,
        db: &PgPool,
        peer: &Peer,
        tier: u32,
        unlock: bool,
    ) -> Result<(i32, u32)> {
        use pb::StatusCode as S;
        let uid = i64::from(peer.player.uid);
        let mut tx = db.begin().await?;
        let (sel,high,base,tiers):(Option<i32>,i32,Option<Vec<u8>>,Option<Vec<u8>>)=sqlx::query_as("SELECT world_selected,world_highest,CASE WHEN world_selected IS NULL THEN main_snapshot END,
            (SELECT tiers FROM of_native_panel_state s WHERE s.uid=p.uid) FROM of_native_players p WHERE p.uid=$1 AND epoch=$2 FOR UPDATE")
            .bind(uid).bind(peer.player.epoch).fetch_one(&mut *tx).await?;
        let current = match sel {
            Some(v) => v as u32,
            None => pb::PlayerMainDataRsp::decode(base.as_deref().unwrap_or_default())?.world_level,
        };
        let highest = pb::WorldLevelAchieveListRsp::decode(tiers.as_deref().unwrap_or_default())?
            .unlock_world_levels
            .into_iter()
            .max()
            .unwrap_or(0)
            .max(high as u32)
            .max(current);
        let Some((_, goals)) = self.tiers.iter().find(|(n, _)| *n == tier) else {
            return Ok((S::BadReq as i32, current));
        };
        let status = if unlock {
            if tier <= highest {
                return Ok((S::Ok as i32, current));
            }
            if tier != highest + 1 {
                S::WorldLevelLocked
            } else {
                let list = self.world(&mut tx, uid).await?;
                if goals.iter().all(|g| {
                    list.achieves
                        .iter()
                        .any(|v| v.achieve_id == g.id && v.count >= g.goal)
                }) {
                    S::Ok
                } else {
                    S::WorldLevelAchieveNotFinish
                }
            }
        } else if tier > highest {
            S::WorldLevelLocked
        } else if tier == current {
            S::WorldLevelNowIn
        } else {
            S::Ok
        };
        if status != S::Ok {
            return Ok((status as i32, current));
        }
        sqlx::query("UPDATE of_native_players SET world_selected=$2,world_highest=$3 WHERE uid=$1")
            .bind(uid)
            .bind(tier as i32)
            .bind(highest.max(tier) as i32)
            .execute(&mut *tx)
            .await?;
        tx.commit().await?;
        Ok((S::Ok as i32, tier))
    }
    async fn world(
        &self,
        db: &mut sqlx::PgConnection,
        uid: i64,
    ) -> Result<pb::WorldLevelAchieveListRsp> {
        let (level,highest,base):(i32,i32,Option<Vec<u8>>)=sqlx::query_as("SELECT p.level,p.world_highest,s.tiers FROM of_native_players p LEFT JOIN of_native_panel_state s USING(uid) WHERE p.uid=$1").bind(uid).fetch_one(&mut *db).await?;
        let saved = pb::WorldLevelAchieveListRsp::decode(base.as_deref().unwrap_or_default())?;
        let highest = saved
            .unlock_world_levels
            .into_iter()
            .max()
            .unwrap_or_default()
            .max(highest as u32);
        let mut observed: HashMap<_, _> = saved
            .achieves
            .into_iter()
            .map(|v| (v.achieve_id, v.count))
            .collect();
        let ids: Vec<i64> = self
            .tiers
            .iter()
            .flat_map(|(_, goals)| goals.iter().map(|g| i64::from(g.id)))
            .collect();
        let earned:Vec<(i64,i64)>=sqlx::query_as("SELECT achievement,count FROM of_native_econ_achievements WHERE uid=$1 AND achievement=ANY($2)").bind(uid).bind(ids).fetch_all(db).await?;
        for (id, count) in earned {
            let v = observed.entry(id as u32).or_default();
            *v = (*v).max(count.max(0) as u64);
        }
        let mut result = pb::WorldLevelAchieveListRsp {
            status: 1,
            ..Default::default()
        };
        for (tier, goals) in &self.tiers {
            if *tier <= highest {
                result.unlock_world_levels.push(*tier)
            }
            for g in goals {
                let saved = observed.get(&g.id).copied().unwrap_or_default();
                result.achieves.push(pb::Achieve {
                    achieve_id: g.id,
                    count: g.goal.min(if g.captain {
                        saved.max(level.max(0) as u64)
                    } else {
                        saved
                    }),
                });
            }
        }
        Ok(result)
    }
}
