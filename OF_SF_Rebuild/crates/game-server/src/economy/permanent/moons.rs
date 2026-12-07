use super::*;
use crate::{network::Peer, scene::Scene, wire::Packet};
use anyhow::Result;
use sqlx::PgPool;

fn moon_scene(id: u32, kind: i32) -> Option<u32> {
    let catalog = &world::DIRECTORY.collections;
    let ix = catalog.binary_search_by_key(&id, |r| r.0).ok()?;
    if catalog[ix].1 != kind {
        return None;
    }
    match id / 1000 % 100 {
        n @ 1..=5 => Some(n),
        n @ 50..=53 => Some(950 + n),
        _ => None,
    }
}
async fn moon(tx: &mut Tx<'_>, map: Option<u32>, uid: i64, r: &Packet) -> Result<(i32, Frames)> {
    let mut frames = vec![];
    let (status, raw) = if r.msg_id == 2577 {
        let q = pb::GetCollectMoonInfoReq::decode(r.body.clone())?;
        let mut response = pb::GetCollectMoonInfoRsp {
            status: 1,
            scene_id: q.scene_id,
            ..Default::default()
        };
        let owned:Vec<(String,i64)>=sqlx::query_as("SELECT system,key FROM of_native_goal_claims WHERE uid=$1 AND system IN ('collected_moons','emotion_moons') ORDER BY key").bind(uid).fetch_all(&mut **tx).await?;
        for (kind, key) in owned {
            let Ok(key) = u32::try_from(key) else {
                continue;
            };
            if kind == "collected_moons" && moon_scene(key, 10) == Some(q.scene_id) {
                response.collected_moon_ids.push(key)
            } else if kind == "emotion_moons" && moon_scene(key, 11) == Some(q.scene_id) {
                response.emotion_moons.push(pb::EmotionMoonInfo {
                    moon_id: key,
                    interacted: true,
                })
            }
        }
        (1, response.encode_to_vec())
    } else if r.msg_id == 2575 {
        let id = pb::CollectMoonReq::decode(r.body.clone())?.moon_id;
        let mut resp = pb::CollectMoonRsp {
            status: 904,
            moon_id: id,
            ..Default::default()
        };
        if map.is_some() && moon_scene(id, 10) == map {
            resp.status = 1;
            let changed=sqlx::query("INSERT INTO of_native_goal_claims VALUES($1,'collected_moons',$2) ON CONFLICT DO NOTHING").bind(uid).bind(i64::from(id)).execute(&mut **tx).await?;
            if changed.rows_affected() > 0 {
                match crate::economy::admin_rewards(tx, uid, &[(124, 5)]).await? {
                    Ok((items, notices)) => {
                        resp.rewards = items;
                        frames = notices;
                    }
                    Err(code) => resp.status = code,
                }
            }
        }
        (resp.status, resp.encode_to_vec())
    } else {
        let id = pb::EmotionMoonInteractReq::decode(r.body.clone())?.emotion_moon_id;
        let mut resp = pb::EmotionMoonInteractRsp {
            status: 3,
            info: None,
        };
        if map.is_some() && moon_scene(id, 11) == map {
            sqlx::query("INSERT INTO of_native_goal_claims VALUES($1,'emotion_moons',$2) ON CONFLICT DO NOTHING").bind(uid).bind(i64::from(id)).execute(&mut **tx).await?;
            resp.status = 1;
            resp.info = Some(pb::EmotionMoonInfo {
                moon_id: id,
                interacted: true,
            });
        }
        (resp.status, resp.encode_to_vec())
    };
    frames.push((r.msg_id + 1, r.packet_id, raw));
    Ok((status, frames))
}
pub(crate) async fn field_request(
    db: &PgPool,
    scene: &Scene,
    p: &Peer,
    r: &Packet,
) -> Result<Frames> {
    let uid = i64::from(p.player.uid);
    let mut tx = db.begin().await?;
    let session = crate::economy::operation_session(&mut tx, uid, p.player.epoch).await?;
    let receipt = crate::economy::payments::Receipt::new(uid, session, r);
    let replayable = !matches!(r.msg_id, 1479 | 2577);
    if replayable {
        if let Some(saved) = receipt.prior(&mut tx).await? {
            return Ok(vec![(r.msg_id + 1, r.packet_id, saved)]);
        }
    }
    let (status, out) = if matches!(r.msg_id, 1479 | 1481 | 1483 | 1485) {
        super::medals::apply(&mut tx, uid, r).await?
    } else {
        let map = scene
            .location(p)
            .filter(|_| scene.dungeon(p).is_none())
            .map(|v| v.0);
        moon(&mut tx, map, uid, r).await?
    };
    if status != 1 {
        tx.rollback().await?;
        return Ok(out);
    }
    if replayable {
        receipt
            .save(&mut tx, &out.last().expect("native response").2)
            .await?;
    }
    tx.commit().await?;
    Ok(out)
}
