use super::*;
use rand::Rng;
use sha2::{Digest, Sha256};

#[derive(Default)]
pub(crate) struct Memory(Mutex<VecDeque<(u32, u32, [u8; 32], Bytes)>>);
impl Memory {
    fn prior(&self, q: &Packet, digest: [u8; 32]) -> Option<Bytes> {
        (q.packet_id != 0)
            .then(|| {
                self.0
                    .lock()
                    .unwrap()
                    .iter()
                    .find(|(i, n, d, _)| (*i, *n, *d) == (q.msg_id, q.packet_id, digest))
                    .map(|a| a.3.clone())
            })
            .flatten()
    }
    fn save(&self, q: &Packet, digest: [u8; 32], body: Bytes) {
        if q.packet_id != 0 {
            let mut v = self.0.lock().unwrap();
            if v.len() == 64 {
                v.pop_front();
            }
            v.push_back((q.msg_id, q.packet_id, digest, body));
        }
    }
}
fn facing(a: pb::Vector3, b: pb::Vector3) -> bool {
    let v = [(a.x, b.x), (a.y, b.y), (a.z, b.z)];
    let (mut dot, mut x2, mut y2) = (0., 0., 0.);
    for (x, y) in v {
        let (x, y) = (f64::from(x), f64::from(y));
        dot += x * y;
        x2 += x * x;
        y2 += y * y;
    }
    let norm = (x2 * y2).sqrt();
    norm > 0. && dot / norm <= rules().clap_dot
}
pub(super) async fn handle(db: &PgPool, p: &Peer, q: &Packet, h: &Here) -> Result<()> {
    let uid = p.player.uid;
    if q.msg_id == 2003 {
        return dice(db, p, q, h).await;
    }
    let digest = Sha256::digest(&q.body).into();
    if let Some(raw) = p.gesture_receipts.prior(q, digest) {
        p.send(q.msg_id + 1, q.packet_id, raw)?;
        return Ok(());
    }
    if q.msg_id == 1999 {
        let v = pb::ClapReq::decode(q.body.clone())?;
        let mut rsp = pb::ClapRsp {
            status: 3,
            movement_id: v.movement_id,
            is_cancel: v.is_cancel,
        };
        if v.movement_id != 1061
            || !h.regular
            || (!v.is_cancel && (v.position.is_none() || v.forward.is_none()))
        {
            return reply(p, q, rsp);
        }
        let mut room = h.room.lock().unwrap();
        if !room.members.contains_key(&uid) {
            return reply(p, q, rsp);
        }
        let mut matched = None;
        if v.is_cancel {
            room.actions.claps.remove(&uid);
        } else {
            let pos = v.position.unwrap();
            let direction = v.forward.unwrap();
            let buddy = room
                .actions
                .claps
                .iter()
                .filter(|(id, _)| {
                    **id != uid
                        && room
                            .members
                            .get(id)
                            .is_some_and(|m| m.peer.room_team() == 0)
                })
                .filter_map(|(&id, &(place, look))| {
                    let d = distance(place, pos);
                    (d <= rules().clap_distance && facing(direction, look)).then_some((d, id))
                })
                .min_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)))
                .map(|v| v.1);
            if let Some(other) = buddy {
                room.actions.claps.remove(&uid);
                room.actions.claps.remove(&other);
                matched = Some(other);
            } else {
                room.actions.claps.insert(uid, (pos, direction));
            }
        }
        rsp.status = 1;
        let bytes = wire(rsp);
        p.gesture_receipts.save(q, digest, bytes.clone());
        let sent = p.send(2000, q.packet_id, bytes);
        if let Some(other) = matched {
            emit(
                &room,
                0,
                2002,
                pb::ClapResultNotice {
                    status: 1,
                    movement_id: 1061,
                    matched_player_id_lst: vec![other, uid],
                },
            );
        }
        sent?;
        return Ok(());
    }
    let v = pb::MultipleActionAcceptReq::decode(q.body.clone())?;
    let other = v.from_player_id;
    let invitation = |room: &Room| -> Option<(u32, i64)> {
        let &(action, until) = room.actions.invites.get(&other)?;
        let rule = rules().pairs.get(&action)?;
        (h.regular
            && uid != other
            && room.members.get(&other)?.peer.room_team() == 0
            && (action == v.action_id || rule.lead == v.action_id)
            && until * 1000 > stamp())
        .then_some((action, until))
    };
    let Some((action, expiry)) = invitation(&h.room.lock().unwrap()) else {
        return reply(p, q, status(1708));
    };
    if !matches!(v.status, 0 | 1) {
        let bytes = wire(status(1));
        p.gesture_receipts.save(q, digest, bytes.clone());
        p.send(1978, q.packet_id, bytes)?;
        return Ok(());
    }
    let limit = rules().pairs[&action].intimacy;
    let points = if limit > 0 {
        sqlx::query_scalar::<_,i64>("SELECT f.intimacy FROM of_native_friends f JOIN of_native_friends g ON g.owner=f.other_uid AND g.other_uid=f.owner AND g.status=2 WHERE f.owner=$1 AND f.other_uid=$2 AND f.status=2").bind(i64::from(uid)).bind(i64::from(other)).fetch_optional(db).await?.unwrap_or(0)
    } else {
        0
    };
    let mut room = h.room.lock().unwrap();
    if invitation(&room) != Some((action, expiry))
        || !room
            .members
            .get(&uid)
            .and_then(lead)
            .zip(room.members.get(&other).and_then(lead))
            .is_some_and(|(a, b)| distance(a, b) <= rules().pair_distance)
    {
        return reply(p, q, status(1708));
    }
    if points < limit {
        return reply(p, q, status(1724));
    }
    room.actions.invites.remove(&other);
    let bytes = wire(status(1));
    p.gesture_receipts.save(q, digest, bytes.clone());
    let sent = p.send(1978, q.packet_id, bytes);
    emit(
        &room,
        0,
        1980,
        pb::SendMultipleActionCompleteNotice {
            status: 1,
            action_id: action,
            from_player_id: other,
            action_player_ids: vec![other, uid],
        },
    );
    sent?;
    Ok(())
}
async fn dice(db: &PgPool, p: &Peer, q: &Packet, h: &Here) -> Result<()> {
    let v = pb::ThrowDiceReq::decode(q.body.clone())?;
    let Some(pos) = v
        .position
        .filter(|_| h.regular && v.dice_id != 0 && v.pips <= 6)
    else {
        return reply(p, q, status(3));
    };
    let uid = i64::from(p.player.uid);
    let mut tx = db.begin().await?;
    let epoch = crate::economy::operation_session(&mut tx, uid, p.player.epoch).await?;
    let receipt = Receipt::new(uid, epoch, q);
    if let Some(raw) = receipt.prior(&mut tx).await? {
        p.send(2004, q.packet_id, raw.into())?;
        return Ok(());
    }
    let pack = match pay(&mut tx, uid, &[rules().die].into()).await? {
        Ok(v) => v,
        Err(e) => return reply(p, q, status(e)),
    };
    let body = wire(status(1));
    receipt.save(&mut tx, &body).await?;
    tx.commit().await?;
    let uid = p.player.uid;
    let mut room = h.room.lock().unwrap();
    let name = room
        .members
        .get(&uid)
        .map(|m| m.view.player_name.clone())
        .context("departed dice roller")?;
    let at = Instant::now();
    let points = if v.pips == 0 {
        rand::thread_rng().gen_range(1..=6)
    } else {
        v.pips
    };
    room.actions.rolls.insert(uid, (at, pos, v.dice_id, points));
    let mut results: Vec<_> = room
        .actions
        .rolls
        .iter()
        .filter_map(|(&other, (start, p, id, n))| {
            let m = room.members.get(&other)?;
            (m.peer.room_team() == 0
                && at.duration_since(*start).as_secs_f64() <= 10.
                && distance(*p, pos) <= rules().dice_distance)
                .then(|| pb::ThrowDiceResult {
                    player_id: other,
                    player_name: m.view.player_name.clone(),
                    dice_id: *id,
                    pips: *n,
                    won_result: 0,
                })
        })
        .collect();
    let best = results.iter().map(|n| n.pips).max().unwrap_or(points);
    let winners = results.iter().filter(|n| n.pips == best).count();
    for r in &mut results {
        if r.pips == best {
            r.won_result = if winners == 1 { 1 } else { 2 };
        }
    }
    let _ = p.send(1400, 0, wire(pack));
    let sent = p.send(2004, q.packet_id, body);
    emit(
        &room,
        0,
        2006,
        pb::ThrowDiceNotice {
            status: 1,
            position: v.position,
            pips: points,
            player_name: name,
            dice_id: v.dice_id,
        },
    );
    emit(
        &room,
        0,
        2008,
        pb::ThrowDiceResultNotice {
            status: 1,
            zone_result_lst: vec![pb::ThrowDiceResultListByZone {
                result_lst: results,
            }],
        },
    );
    sent?;
    Ok(())
}
