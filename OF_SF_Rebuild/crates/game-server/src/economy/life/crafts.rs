use super::*;
use crate::economy::{catalog as items, prayer, shop};
use rand::{rngs::OsRng, Rng};

use super::pictorial::{achievements, add_book, book_item, claim, counts, pictorial_counts};

pub(super) async fn panel(
    tx: &mut Tx<'_>,
    uid: i64,
    q: &Packet,
    out: &mut Frames,
) -> Result<Reply, sqlx::Error> {
    if q.msg_id == 1387 {
        return claim(tx, uid, decode(&q.body)?, out).await;
    }
    let kind = decode::<pb::GetLifeInfoReq>(&q.body)?.life_type;
    let career = get()?.careers.get(&kind);
    Ok(match q.msg_id {
        1365 => {
            let mut r = pb::GetOneTypeLifePictorialBookCountRsp::default();
            let Some(career) = career else {
                return Ok(rsp!(r, 3));
            };
            r.life_achieve_count_lst = pictorial_counts(tx, uid, kind, career)
                .await?
                .into_iter()
                .map(|(id, count)| pb::LifeAchieveCount { id, count })
                .collect();
            rsp!(r, OK)
        }
        1369 => {
            let mut r = pb::GetLifeInfoRsp::default();
            let Some(c) = career else {
                return Ok(rsp!(r, 3));
            };
            let life = base(tx, uid, kind).await?;
            if life.level == 0 {
                return Ok(rsp!(r, 3));
            }
            r.life_base_info = Some(life);
            r.life_skill = Some(pb::LifeSkill {
                life_type: kind,
                life_skill_info: skills::entries(tx, uid, kind, c).await?,
            });
            r.life_achieve = Some(achievements(tx, uid, kind, c).await?);
            rsp!(r, OK)
        }
        1391 => {
            let mut r = pb::GetLifeAchieveRsp::default();
            let Some(c) = career else {
                return Ok(rsp!(r, 30));
            };
            r.life_achieve = Some(achievements(tx, uid, kind, c).await?);
            rsp!(r, OK)
        }
        1389 => {
            let mut r = pb::LifeLeveUpRsp::default();
            let Some(c) = career else {
                return Ok(rsp!(r, 3));
            };
            let mut b = base(tx, uid, kind).await?;
            let Some(t) = c.levels.get(&b.level) else {
                return Ok(rsp!(r, 12));
            };
            r.life_base_info = Some(b);
            if !c.levels.contains_key(&(b.level + 1)) {
                return Ok(rsp!(r, 1378));
            }
            let xp = num(t, "upgrade_level_by_proficiency", 0);
            if b.proficiency_value < xp {
                return Ok(rsp!(r, 1376));
            }
            let pre = if kind == 2 {
                "up_level_need_item"
            } else {
                "need_item"
            };
            let id = num(t, &format!("{pre}_i_d"), 0);
            let mut pay_trade = Trade::load(tx, uid, &[id.into()]).await?;
            if let Err(s) = pay(
                &mut pay_trade,
                &[(id, i64::from(num(t, &format!("{pre}_count"), 0)))],
            ) {
                return Ok(rsp!(r, s));
            }
            b.level += 1;
            b.proficiency_value -= xp;
            save_base(tx, uid, &b).await?;
            r.life_base_info = Some(b);
            out.push((1400, 0, pay_trade.save(tx, uid).await?.encode_to_vec()));
            rsp!(r, OK)
        }
        _ => return Err(invalid("unknown profession panel")),
    })
}
pub(super) async fn proficiency(
    tx: &mut Tx<'_>,
    uid: i64,
    aid: u32,
    day: &str,
    old: u32,
    next: u32,
    rule: &Value,
    task: &Value,
) -> Result<u32, sqlx::Error> {
    let start:i64=sqlx::query_scalar("INSERT INTO of_native_life_daily VALUES($1,$2,$3,$4) ON CONFLICT(uid,day,goal) DO UPDATE SET initial=of_native_life_daily.initial RETURNING initial").bind(uid).bind(day).bind(i64::from(aid)).bind(i64::from(old)).fetch_one(&mut **tx).await?;
    let tier = |v: u32| {
        (v.saturating_sub(start as u32) / num(rule, "count_param", 1).max(1)).min(num(
            task,
            "complete_limit",
            u32::MAX,
        ))
    };
    Ok((tier(next) - tier(old)).saturating_mul(num(task, "proficiency", 0)))
}
pub(super) async fn set_count(
    tx: &mut Tx<'_>,
    uid: i64,
    aid: u32,
    total: u32,
) -> Result<(), sqlx::Error> {
    sqlx::query("INSERT INTO of_native_econ_achievements VALUES($1,$2,$3) ON CONFLICT(uid,achievement) DO UPDATE SET count=excluded.count").bind(uid).bind(i64::from(aid)).bind(i64::from(total)).execute(&mut **tx).await?;
    Ok(())
}
async fn note(
    tx: &mut Tx<'_>,
    uid: i64,
    b: &mut pb::LifeBaseInfo,
    c: &Career,
    recipe: &Value,
    item: u32,
    success: bool,
    fire: bool,
    stamp: i64,
    out: &mut Frames,
) -> Result<(), sqlx::Error> {
    let kind = b.life_type;
    let goals = &get()?.goals;
    let cook = kind == 1;
    let daily = list(&c.levels[&b.level], c.level_tasks)
        .iter()
        .map(|r| (num(r, "achieve_condition_i_d", 0), r))
        .collect::<Map<_, _>>();
    let atlas = if success {
        list(recipe, c.recipe_tasks)
            .iter()
            .map(|r| num(r, "achieve_condition_i_d", 0))
            .collect::<Set<_>>()
    } else {
        Set::new()
    };
    let ids = daily
        .keys()
        .copied()
        .chain(atlas.iter().copied())
        .collect::<Set<_>>();
    let previous = counts(tx, uid, &ids).await?;
    let previous_book = if success {
        add_book(tx, uid, kind, item, 1).await?.saturating_sub(1)
    } else {
        0
    };
    let mut changed = vec![];
    let mut gain = 0u32;
    let day = shop::calendar::format(stamp + (if cook { 3 } else { 4 }) * 3600);
    let tag = items::get()?.items.get(&item).map(|v| v.tag);
    let tool = if fire {
        3
    } else {
        num(recipe, "new_cook_tool_type", 2)
    };
    for aid in ids {
        let Some(rule) = goals.get(&aid) else {
            continue;
        };
        let condition = num(rule, "new_achieve_condition", 0);
        let params = list(rule, "param");
        let is = |n: u32| params.len() == 1 && params[0].as_u64() == Some(n.into());
        let matched = if cook {
            match condition {
                20 => success && is(item),
                22 => success && params.is_empty(),
                21 => success && is(tool),
                23 => !success && params.is_empty(),
                _ => false,
            }
        } else {
            match condition {
                55..=57 => params.iter().any(|v| v.as_u64() == Some(item.into())),
                48 => kind == 5,
                51 => kind == 5 && tag == Some(8),
                47 => kind == 3,
                46 => kind == 4,
                49 => kind == 4 && tag == Some(8),
                _ => false,
            }
        };
        let stored = *previous.get(&aid).unwrap_or(&0);
        let old = if atlas.contains(&aid) && book_item(kind, rule) == Some(item) {
            stored.max(previous_book)
        } else {
            stored
        };
        if !matched {
            if old > stored {
                set_count(tx, uid, aid, old).await?;
            }
            continue;
        }
        let count = old.saturating_add(1);
        set_count(tx, uid, aid, count).await?;
        changed.push(pb::Achieve {
            achieve_id: aid,
            count: count.into(),
        });
        if let Some(task) = daily.get(&aid) {
            gain = gain.saturating_add(
                proficiency(tx, uid, aid, &day[..10], old, count, rule, task).await?,
            );
        }
    }
    if !changed.is_empty() {
        out.push((
            1378,
            0,
            pb::LifeAchieveNotice {
                status: OK,
                life_achieves: vec![pb::LifeAchieve {
                    life_type: kind,
                    life_achieve: changed,
                    ..Default::default()
                }],
            }
            .encode_to_vec(),
        ));
    }
    gain_proficiency(tx, uid, b, gain, out).await
}
pub(super) async fn gain_proficiency(
    tx: &mut Tx<'_>,
    uid: i64,
    b: &mut pb::LifeBaseInfo,
    gain: u32,
    out: &mut Frames,
) -> Result<(), sqlx::Error> {
    if gain > 0 {
        b.proficiency_value = b.proficiency_value.saturating_add(gain);
        save_base(tx, uid, b).await?;
        out.push((
            1368,
            0,
            pb::LifeProficiencyNotice {
                status: OK,
                life_proficiency: Some(pb::LifeProficiency {
                    life_type: b.life_type,
                    proficiency_value: b.proficiency_value,
                }),
            }
            .encode_to_vec(),
        ));
    }
    Ok(())
}
pub(super) async fn produce(
    tx: &mut Tx<'_>,
    uid: i64,
    q: &Packet,
    stamp: i64,
    out: &mut Frames,
) -> Result<Reply, sqlx::Error> {
    let (kind, id, fire) = match q.msg_id {
        1379 => {
            let v: pb::CookingFoodReq = decode(&q.body)?;
            (1, v.food_id, v.has_camp_fire)
        }
        1381 => (3, decode::<pb::MakePropReq>(&q.body)?.make_id, false),
        1383 => (
            4,
            decode::<pb::HandicraftReq>(&q.body)?.handicraft_id,
            false,
        ),
        1385 => (5, decode::<pb::SewingReq>(&q.body)?.sewing_id, false),
        _ => return Err(invalid("unknown crafting message")),
    };
    let mut r = pb::CookingFoodRsp::default();
    let c = &get()?.careers[&kind];
    let Some(row) = c.recipes.get(&id) else {
        return Ok(rsp!(r, 12));
    };
    let cooking = kind == 1;
    let now = shop::calendar::format(stamp + 28800);
    if !cooking
        && (row["opening_time"].as_str().unwrap_or("") > now.as_str()
            || row["closing_time"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("9999")
                < now.as_str())
    {
        return Ok(rsp!(r, 30));
    }
    let mut life = base(tx, uid, kind).await?;
    if cooking && life.level == 0 {
        life.level = 1
    }
    if life.level < num(row, &format!("{}_level", c.prefix), 1) {
        return Ok(rsp!(r, 251));
    }
    let mut costs = vec![];
    let mut ingredients = vec![];
    let energy = (
        num(row, "need_item_i_d", 0),
        i64::from(num(row, "need_item_count", 0)),
    );
    if !cooking {
        costs.push(energy);
    }
    for v in list(
        row,
        &if cooking {
            "cook_food_items".into()
        } else {
            format!("{}_items", c.prefix)
        },
    ) {
        let pre = if cooking { "food_item" } else { "item" };
        add(
            &mut ingredients,
            num(v, &format!("{pre}_i_d"), 0),
            num(v, &format!("{pre}_count"), 0).into(),
        );
    }
    for &(id, n) in &ingredients {
        add(&mut costs, id, n);
    }
    if cooking {
        add(&mut costs, energy.0, energy.1);
    }
    let formula = num(row, "need_formula_item_i_d", 0);
    let output = num(row, "get_item_i_d", 0);
    let keys = costs
        .iter()
        .map(|k| k.0)
        .chain([formula, output, 5013000])
        .map(i64::from)
        .collect::<Vec<_>>();
    let mut trade = Trade::load(tx, uid, &keys).await?;
    if formula != 0 && trade.balance(formula) < 1 {
        return Ok(rsp!(r, 13));
    }
    if let Err(s) = pay(&mut trade, &costs) {
        return Ok(rsp!(r, s));
    }
    let effect = match kind {
        1 => 0,
        3 => 18,
        4 => 17,
        _ => 7,
    };
    let chance = (row["successful_probability"].as_f64().unwrap_or_default()
        + skills::effects(tx, uid, kind)
            .await?
            .get(&effect)
            .copied()
            .unwrap_or_default())
    .clamp(0., 1.);
    let success = OsRng.gen_bool(chance);
    let product = if cooking && !success { 5013000 } else { output };
    let Some(item) = items::get()?.items.get(&product) else {
        return Ok(rsp!(r, 3));
    };
    if matches!(item.tag, 2 | 3 | 5 | 7 | 17 | 53 | 56) || trade.balance(product) >= u32::MAX.into()
    {
        return Ok(rsp!(r, 3));
    }
    let mut result = pb::LifeCommonResult {
        life_type: kind,
        is_success: success,
        ..Default::default()
    };
    if cooking && !success {
        for &(id, n) in &ingredients {
            if trade.change(id, n).is_err() {
                return Ok(rsp!(r, 3));
            }
            result.skill_return_items.push(pb::BaseItem {
                item_id: id,
                num: n,
                ..Default::default()
            });
        }
    }
    if cooking || success {
        if trade.grant(product, None).is_err() {
            return Ok(rsp!(r, 3));
        }
        let Some(d) = trade.current(product) else {
            return Ok(rsp!(r, 3));
        };
        result.result_items.push(delta(d.clone(), 1));
        add(&mut costs, product, 0);
    }
    let mut pack = trade.save(tx, uid).await?;
    if success
        && item.tag == 21
        && !pack
            .items
            .iter()
            .any(|d| d.main_item.as_ref().is_some_and(|m| m.item_id == product))
    {
        pack.items.extend(result.result_items.iter().cloned());
    }
    order(&mut pack, &costs);
    if cooking {
        out.push((1400, 0, pack.encode_to_vec()));
    }
    if success && !cooking {
        let event = match kind {
            3 => 50,
            4 => 49,
            _ => 51,
        };
        out.extend(
            prayer::record(tx, uid, event, &[], 1)
                .await?
                .into_iter()
                .map(|(i, b)| (i, 0, b)),
        );
        if kind == 4 {
            if let Some(peer) = crate::network::current_peer(uid as u32) {
                out.extend(
                    crate::economy::regular_record(
                        tx,
                        uid,
                        46,
                        1,
                        None,
                        crate::economy::steam(&peer.resource_version, &peer.client_version),
                    )
                    .await?,
                );
            }
            out.extend(crate::dungeon::part_time::record(tx,uid,46,1).await?);
        }
    }
    if cooking || success {
        note(
            tx, uid, &mut life, c, row, product, success, fire, stamp, out,
        )
        .await?;
    }
    if cooking && success {
        out.extend(
            prayer::record(tx, uid, 22, &[], 1)
                .await?
                .into_iter()
                .map(|(i, b)| (i, 0, b)),
        );
        if let Some(p) = crate::network::current_peer(uid as u32) {
            crate::story::directory::fact(tx, &p, 168, None, out)
                .await
                .map_err(|e| sqlx::Error::Protocol(e.to_string()))?;
        }
    }
    if !cooking {
        out.push((1400, 0, pack.encode_to_vec()));
    }
    r.life_common_result = Some(result);
    Ok(rsp!(r, OK))
}
