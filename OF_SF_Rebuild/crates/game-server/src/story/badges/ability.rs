use super::*;
use crate::economy::payments::Receipt;

async fn level(tx: &mut Tx<'_>, uid: i64, id: u32) -> Result<Option<u32>> {
    let (native, prior): (Option<i32>, Option<Vec<u8>>) = sqlx::query_as(
        "SELECT
        (SELECT level FROM of_native_learned_abilities WHERE uid=$1 AND ability=$2),
        (SELECT abilities FROM of_native_panel_state WHERE uid=$1)",
    )
    .bind(uid)
    .bind(i64::from(id))
    .fetch_one(&mut **tx)
    .await?;
    let raw = pb::PlayerAbilityListRsp::decode(prior.as_deref().unwrap_or_default())?
        .ability_list
        .into_iter()
        .find(|a| a.ability_id == id)
        .map(|a| a.level);
    Ok(raw.max(native.map(|v| v as u32)))
}

async fn apply(
    tx: &mut Tx<'_>,
    uid: i64,
    id: u32,
    r: &mut pb::PlayerAbilityLevelUpRsp,
    out: &mut Frames,
) -> Result<i32> {
    let Some(rule) = RULES.abilities.get(&id) else {
        return Ok(12);
    };
    let level = match level(tx, uid, id).await? {
        Some(v) if v > rule.levels.keys().copied().max().unwrap_or_default() => return Ok(3),
        Some(v) => v,
        None if owned(tx, uid, rule.manual).await? => 0,
        None => return Ok(1340),
    };
    r.ability = Some(pb::PlayerAbility {
        ability_id: id,
        level,
    });
    let Some(&(item, cost, effect)) = rule.levels.get(&(level + 1)) else {
        return Ok(1341);
    };
    let previous = rule.levels.get(&level).map(|r| r.2);
    let mut keys = vec![i64::from(item), i64::from(effect)];
    keys.extend(previous.map(i64::from));
    let mut trade = Trade::load(tx, uid, &keys).await?;
    let has_previous = previous.is_some_and(|p| trade.balance(p) > 0);
    let mut deltas = vec![(item, -cost)];
    if let Some(old) = previous.filter(|&v| v != effect && has_previous) {
        if old == item {
            deltas[0].1 -= 1;
        } else {
            deltas.push((old, -1));
        }
    }
    for &(key, delta) in &deltas {
        if trade.balance(key) < -delta {
            return Ok(13);
        }
    }
    if previous != Some(effect) || !has_previous {
        if trade.balance(effect) >= i64::from(u32::MAX) {
            return Ok(3);
        }
        if let Some(pair) = deltas.iter_mut().find(|r| r.0 == effect) {
            pair.1 += 1;
        } else {
            deltas.push((effect, 1));
        }
    }
    for &(key, delta) in &deltas {
        if let Err(e) = trade.change(key, delta) {
            return Ok(e);
        }
    }
    r.items = deltas
        .iter()
        .filter_map(|(key, _)| trade.current(*key).cloned())
        .collect();
    let mut pack = trade.save(tx, uid).await?;
    pack.items.clone_from(&r.items);
    out.push(native(1400, 0, pack));
    sqlx::query("INSERT INTO of_native_learned_abilities(uid,ability,level) VALUES($1,$2,$3) ON CONFLICT(uid,ability) DO UPDATE SET level=excluded.level")
        .bind(uid).bind(i64::from(id)).bind((level+1) as i32).execute(&mut **tx).await?;
    r.ability = Some(pb::PlayerAbility {
        ability_id: id,
        level: level + 1,
    });
    out.extend(
        crate::progress::increment(tx, uid, 138, crate::progress::Audience::Book)
            .await?
            .into_iter()
            .map(|(id, body)| (id, 0, body)),
    );
    Ok(1)
}

pub(super) async fn upgrade(mut tx: Tx<'_>, p: &Peer, req: &Packet) -> Result<bool> {
    let uid = i64::from(p.player.uid);
    let session: i64 =
        sqlx::query_scalar("SELECT economic_session FROM of_native_players WHERE uid=$1")
            .bind(uid)
            .fetch_one(&mut *tx)
            .await?;
    let receipt = Receipt::new(uid, session, req);
    if let Some(raw) = receipt.prior(&mut tx).await? {
        tx.commit().await?;
        p.send(1614, req.packet_id, raw.into())?;
        return Ok(true);
    }
    let mut out = vec![];
    let mut r = pb::PlayerAbilityLevelUpRsp::default();
    r.status = apply(
        &mut tx,
        uid,
        pb::PlayerAbilityLevelUpReq::decode(req.body.clone())?.ability_id,
        &mut r,
        &mut out,
    )
    .await?;
    if r.status == 1 {
        receipt.save(&mut tx, &r.encode_to_vec()).await?;
    }
    out.push(native(1614, req.packet_id, r));
    tx.commit().await?;
    send(p, out)?;
    Ok(true)
}
