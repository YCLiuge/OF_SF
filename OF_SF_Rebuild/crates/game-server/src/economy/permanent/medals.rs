//! Character progress and both free and premium national medal reward tracks.
use super::*;
use anyhow::Result;
use std::collections::BTreeMap;

#[derive(Deserialize)]
pub(super) struct Track {
    breaks: Vec<u32>,
    medals: Vec<[u32; 5]>,
    tiers: Vec<[u32; 6]>,
}
#[derive(Default)]
struct Award {
    status: i32,
    items: Vec<pb::ItemDetail>,
    notices: Frames,
}

async fn list(
    tx: &mut Tx<'_>,
    uid: i64,
    a: &pb::Character,
    t: &Track,
) -> Result<pb::GetCharacterAchievementListRsp> {
    let id = a.character_id;
    let mut badges: BTreeSet<_> = a.rewarded_achievement_id_lst.iter().copied().collect();
    let mut tiers: BTreeSet<_> = a.reward_index_lst.iter().copied().collect();
    let history:Vec<(String,String)>=sqlx::query_as("SELECT kind,key FROM of_native_world_receipts WHERE uid=$1 AND kind IN ('chr_badge','chr_achieve') AND key LIKE $2")
        .bind(uid).bind(format!("{id}:%")).fetch_all(&mut **tx).await?;
    for (kind, raw) in history {
        if let Some(n) = raw.split_once(':').and_then(|(_, key)| key.parse().ok()) {
            if kind == "chr_badge" {
                badges.insert(n);
            } else {
                tiers.insert(n);
            }
        }
    }
    let mut totals = BTreeMap::new();
    for &[_, _, _, item, n] in &t.medals {
        *totals.entry(item).or_insert(0u32) += n;
    }
    let guaranteed: BTreeSet<_> = t
        .tiers
        .iter()
        .filter_map(|&[n, _, item, amount, reward, _]| {
            (tiers.contains(&n) && reward != 0 && totals.get(&item).is_some_and(|v| *v <= amount))
                .then_some(item)
        })
        .collect();
    let keys: Vec<i64> = t.medals.iter().map(|m| i64::from(m[0])).collect();
    let counts:BTreeMap<i64,i64>=sqlx::query_as("SELECT achievement,count FROM of_native_econ_achievements WHERE uid=$1 AND achievement=ANY($2)").bind(uid).bind(keys).fetch_all(&mut **tx).await?.into_iter().collect();
    let mut result = pb::GetCharacterAchievementListRsp {
        status: 1,
        character_id: id,
        is_unlocked_payment: a.is_unlock_payment,
        ..Default::default()
    };
    result.has_rewarded_ids = t
        .tiers
        .iter()
        .filter_map(|&[k, _, _, _, r, _]| (r != 0 && tiers.contains(&k)).then_some(k))
        .collect();
    result.has_rewarded_ids.sort_unstable();
    for &[goal, target, condition, medal, _] in &t.medals {
        let claimed = badges.contains(&goal) || guaranteed.contains(&medal);
        let fact = match condition {
            35 => a.level,
            87 => a.star,
            90 => t.breaks.iter().filter(|v| **v <= a.max_level).count() as u32,
            _ => 0,
        };
        let observed = counts
            .get(&i64::from(goal))
            .copied()
            .unwrap_or(0)
            .max(i64::from(fact));
        result.character_achievement_lst.push(pb::Achieve {
            achieve_id: goal,
            count: if claimed {
                u64::from(target)
            } else {
                observed.min(i64::from(target)) as u64
            },
        });
        if claimed {
            result.rewarded_id_lst.push(goal);
        }
    }
    result.rewarded_id_lst.sort_unstable();
    Ok(result)
}
async fn reward(
    tx: &mut Tx<'_>,
    uid: i64,
    c: &mut pb::Character,
    t: &Track,
    info: &pb::GetCharacterAchievementListRsp,
    key: u32,
    badge: bool,
) -> Result<Award> {
    let status = |code| Award {
        status: code,
        ..Default::default()
    };
    let (item, n, system) = if badge {
        let Some(&[_, target, _, item, n]) = t.medals.iter().find(|row| row[0] == key) else {
            return Ok(status(12));
        };
        if info.rewarded_id_lst.contains(&key) {
            return Ok(status(1));
        }
        if !info
            .character_achievement_lst
            .iter()
            .any(|a| a.achieve_id == key && a.count >= u64::from(target))
        {
            return Ok(status(1450));
        }
        (item, n, "chr_badge")
    } else {
        let Some(&[_, paid, medal, need, item, n]) = t.tiers.iter().find(|r| r[0] == key) else {
            return Ok(status(12));
        };
        if info.has_rewarded_ids.contains(&key) {
            return Ok(status(1));
        }
        if paid != 0 && !c.is_unlock_payment {
            return Ok(status(30));
        }
        let balance = Trade::load(tx, uid, &[i64::from(medal)])
            .await?
            .balance(medal);
        let earned: i64 = t
            .medals
            .iter()
            .filter(|r| r[3] == medal && info.rewarded_id_lst.contains(&r[0]))
            .map(|r| i64::from(r[4]))
            .sum();
        if balance.max(earned) < i64::from(need) {
            return Ok(status(1450));
        }
        (item, n, "chr_achieve")
    };
    if item == 0 || n == 0 {
        return Ok(status(12));
    }
    let (items, notices) =
        match crate::economy::admin_rewards(tx, uid, &[(item, i64::from(n))]).await? {
            Ok(v) => v,
            Err(s) => return Ok(status(s)),
        };
    if badge {
        c.rewarded_achievement_id_lst.push(key)
    } else {
        c.reward_index_lst.push(key)
    }
    sqlx::query("INSERT INTO of_native_world_receipts VALUES($1,$2,$3) ON CONFLICT DO NOTHING")
        .bind(uid)
        .bind(system)
        .bind(format!("{}:{key}", c.character_id))
        .execute(&mut **tx)
        .await?;
    Ok(Award {
        status: 1,
        items,
        notices,
    })
}
pub(super) async fn apply(
    tx: &mut Tx<'_>,
    uid: i64,
    r: &crate::wire::Packet,
) -> Result<(i32, Frames)> {
    let (id, key) = match r.msg_id {
        1479 => (
            pb::GetCharacterAchievementListReq::decode(r.body.clone())?.character_id,
            0,
        ),
        1481 => {
            let q = pb::GetCharacterAchievementAwardReq::decode(r.body.clone())?;
            (q.character_id, q.reward_index)
        }
        1483 => (
            pb::GetCharacterAchievementUnlockPaymentReq::decode(r.body.clone())?.character_id,
            0,
        ),
        _ => {
            let q = pb::GetCharacterAchievementBadgeAwardReq::decode(r.body.clone())?;
            (q.character_id, q.achievement_id)
        }
    };
    let fresh: bool =
        sqlx::query_scalar("SELECT main_snapshot IS NULL FROM of_native_players WHERE uid=$1")
            .bind(uid)
            .fetch_one(&mut **tx)
            .await?;
    let mut roster = crate::economy::gear::roster(tx, uid, fresh).await?;
    let (Some(c), Some(t)) = (roster.get_mut(&id), world::DIRECTORY.actor_tracks.get(&id)) else {
        return Ok((
            430,
            vec![(
                r.msg_id + 1,
                r.packet_id,
                pb::GetCharacterAchievementListRsp {
                    status: 430,
                    ..Default::default()
                }
                .encode_to_vec(),
            )],
        ));
    };
    let before = c.clone();
    let info = list(tx, uid, c, t).await?;
    let mut result = Award {
        status: 1,
        ..Default::default()
    };
    let raw = match r.msg_id {
        1479 => info.encode_to_vec(),
        1483 => {
            c.is_unlock_payment = true;
            pb::GetCharacterAchievementUnlockPaymentRsp {
                status: 1,
                character_id: id,
                is_unlock: true,
                ..Default::default()
            }
            .encode_to_vec()
        }
        _ => {
            let badge = r.msg_id == 1485;
            result = reward(tx, uid, c, t, &info, key, badge).await?;
            let mut known = if badge {
                info.rewarded_id_lst
            } else {
                info.has_rewarded_ids
            };
            if result.status == 1 {
                if !known.contains(&key) {
                    known.push(key);
                    known.sort_unstable();
                }
            } else {
                known.clear();
            }
            if badge {
                pb::GetCharacterAchievementBadgeAwardRsp {
                    status: result.status,
                    update_items: result.items,
                    achieves: if result.status == 1 {
                        info.character_achievement_lst
                    } else {
                        vec![]
                    },
                    rewarded_achievement_id_lst: known,
                }
                .encode_to_vec()
            } else {
                pb::GetCharacterAchievementAwardRsp {
                    status: result.status,
                    character_id: id,
                    rewarded_index_lst: known,
                    items: result.items,
                }
                .encode_to_vec()
            }
        }
    };
    if *c != before {
        sqlx::query("INSERT INTO of_native_econ_characters VALUES($1,$2,$3) ON CONFLICT(uid,character_id) DO UPDATE SET payload=excluded.payload").bind(uid).bind(i64::from(id)).bind(c.encode_to_vec()).execute(&mut **tx).await?;
    }
    result.notices.push((r.msg_id + 1, r.packet_id, raw));
    Ok((result.status, result.notices))
}
