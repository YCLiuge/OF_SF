use super::*;
enum Dispatch {
    Users(Notice),
    Beacon(i64, Vec<u32>, pb::MpBeacon),
    RoundSeat(u32,u32),
}
#[derive(Default)]
pub(super) struct Effects {
    queue: Vec<Dispatch>,
    pub late: Vec<(u32, Bytes)>,
}
impl Effects {
    pub fn push(&mut self, n: Notice) {
        self.queue.push(Dispatch::Users(n))
    }
    pub fn round_seat(&mut self, uid:u32,team:u32) {
        self.queue.push(Dispatch::RoundSeat(uid,team))
    }
    pub fn commit(self, teams: &Teams, s: &Scene) -> Vec<(u32, Bytes)> {
        for next in self.queue {
            let (team, prior, b) = match next {
                Dispatch::Users(n) => {
                    publish(s, vec![n]);
                    continue;
                }
                Dispatch::RoundSeat(uid,id) => {
                    if let Some(p)=s.online_peer(uid){p.mp_room.store(id,std::sync::atomic::Ordering::Release);if id!=0{s.depart_vehicle(&p)}}
                    continue;
                }
                Dispatch::Beacon(t, old, b) => (t, old, b),
            };
            {
                let mut roles = teams.beacon_roles.lock().unwrap();
                for uid in prior {
                    if roles.get(&uid) == Some(&team) {
                        roles.remove(&uid);
                    }
                }
                if b.status != 0 {
                    for uid in b.members.keys() {
                        roles.insert(*uid, team);
                    }
                }
            }
            {
                let mut active = teams.courses.running.lock().unwrap();
                if b.status == 4 {
                    active.insert(team);
                } else {
                    active.remove(&team);
                }
            }
            s.publish_beacon(b);
        }
        self.late
    }
}
pub(super) async fn get(tx: &mut Tx<'_>, id: i64) -> Result<Option<pb::MpBeacon>> {
    let b: Option<Vec<u8>> =
        sqlx::query_scalar("SELECT data FROM of_native_mp_beacons WHERE team=$1")
            .bind(id)
            .fetch_optional(&mut **tx)
            .await?;
    Ok(b.as_deref().map(pb::MpBeacon::decode).transpose()?)
}
pub(super) fn nearby(s: &Scene, p: &Peer, b: &pb::MpBeacon, range: i64) -> bool {
    if s.location(p) != Some((b.scene_id, b.channel_label)) || s.dungeon(p).is_some() {
        return false;
    }
    let Some(pos) = s.actor_snapshot(p).and_then(|v| v.team?.char1?.pos) else {
        return false;
    };
    let other = b.position.unwrap_or_default();
    let d = |v: i32, w: i32| {
        let n = i128::from(v) - i128::from(w);
        n * n
    };
    d(pos.x, other.x) + d(pos.y, other.y) + d(pos.z, other.z) <= i128::from(100 * range).pow(2)
}
pub(super) fn local_clear(p: &Peer) -> Bytes {
    bytes(pb::SceneMpBeaconNotice {
        status: 1,
        beacons: [(p.player.uid, pb::MpBeacon::default())].into(),
    })
}
impl Teams {
    pub(super) async fn relay(
        &self,
        tx: &mut Tx<'_>,
        team: &Team,
        b: &mut pb::MpBeacon,
        e: &mut Effects,
        removed: bool,
        prior: Vec<u32>,
    ) -> Result<()> {
        let before = b.can_start;
        if removed {
            b.status = 0;
            b.can_start = false;
            sqlx::query("DELETE FROM of_native_mp_beacons WHERE team=$1")
                .bind(team.0)
                .execute(&mut **tx)
                .await?;
        } else {
            let mode = self
                .mode(team.3 as u32, team.4 as u32)
                .context("beacon mode")?;
            let old = std::mem::take(&mut b.members);
            b.members = roster::ids(tx, team.0)
                .await?
                .into_iter()
                .map(|u| (u, i64::from(u) == team.2 || old.get(&u) == Some(&true)))
                .collect();
            b.owner_id = team.2 as u32;
            b.name = team.1.clone();
            let gameplay_id = b.mode_info.as_ref().map_or(0, |m| m.gameplay_id);
            if b.status != 4 || gameplay_id == 0 {
                b.mode_info = Some(pb::MpGameModeInfo {
                    mode_id: team.3 as u32,
                    sub_mode_id: mode.sub,
                    game_mode: mode.play,
                    ..Default::default()
                });
            }
            b.can_start = b.status == 3
                && b.members.len() >= mode.min as usize
                && b.members.values().all(|v| *v);
            sqlx::query("INSERT INTO of_native_mp_beacons VALUES($1,$2,$3) ON CONFLICT(team) DO UPDATE SET owner=excluded.owner,data=excluded.data").bind(team.0).bind(team.2).bind(b.encode_to_vec()).execute(&mut **tx).await?;
        }
        let all: Vec<_> = b.members.keys().copied().collect();
        e.push((
            all.clone(),
            2418,
            bytes(pb::MpTeamBeaconNotice {
                status: 1,
                team_id: team.0 as u32,
                beacon: Some(b.clone()),
            }),
        ));
        if before != b.can_start {
            e.push((
                all,
                2430,
                bytes(pb::MpBeaconCanStartNotice {
                    status: 1,
                    team_id: team.0 as u32,
                    can_start: b.can_start,
                }),
            ))
        }
        e.queue.push(Dispatch::Beacon(team.0, prior, b.clone()));
        Ok(())
    }
    pub(super) async fn refresh(
        &self,
        tx: &mut Tx<'_>,
        t: &Team,
        e: &mut Effects,
        remove: bool,
    ) -> Result<()> {
        if let Some(mut b) = get(tx, t.0).await? {
            let prior = b.members.keys().copied().collect();
            self.relay(tx, t, &mut b, e, remove, prior).await?;
        }
        Ok(())
    }
    pub async fn departed(
        &self,
        db: &PgPool,
        s: &Scene,
        p: &Peer,
        old: (u32, u32),
        disconnected: bool,
    ) -> Result<()> {
        let team = self
            .beacon_roles
            .lock()
            .unwrap()
            .get(&p.player.uid)
            .copied();
        let Some(team) = team else { return Ok(()) };
        let _g = self.gate(team).await;
        let mut tx = db.begin().await?;
        let Some(t) = self.team(&mut tx, team).await? else {
            return Ok(());
        };
        let Some(mut b) = get(&mut tx, team).await? else {
            return Ok(());
        };
        if old != (b.scene_id, b.channel_label) || !b.members.contains_key(&p.player.uid) {
            return Ok(());
        }
        if let Some(mut round) = rounds::get(&mut tx, team).await? {
            let mut out = Effects::default();
            if round.active.contains(&p.player.uid) {
                if disconnected && round.start == 0 {
                    self.close_round(&mut tx, &t, &mut out).await?;
                } else if !disconnected {
                    rounds::play::lock_players(&mut tx, team).await?;
                    self.withdraw(&mut tx, &t, &mut round, p.player.uid, &mut out)
                        .await?;
                }
            }
            tx.commit().await?;
            out.commit(self, s);
            return Ok(());
        }
        let remove = t.2 == i64::from(p.player.uid);
        if !remove && b.members.get(&p.player.uid) != Some(&true) {
            return Ok(());
        }
        let prior = b.members.keys().copied().collect();
        if !remove {
            b.members.insert(p.player.uid, false);
        }
        let mut out = Effects::default();
        self.relay(&mut tx, &t, &mut b, &mut out, remove, prior)
            .await?;
        tx.commit().await?;
        out.commit(self, s);
        Ok(())
    }
    pub(super) async fn beacon(
        &self,
        tx: &mut Tx<'_>,
        s: &Scene,
        p: &Peer,
        q: &Packet,
        t: &Team,
        out: &mut Effects,
    ) -> Result<Bytes> {
        let id = t.0 as u32;
        let saved = get(tx, t.0).await?;
        let prior = saved
            .iter()
            .flat_map(|b| b.members.keys().copied())
            .collect();
        if q.msg_id == 2469 {
            let r = pb::MpBeaconPlayerReadyReq::decode(q.body.clone())?;
            if r.team_id != 0 && r.team_id != id {
                return Ok(failure(1608));
            }
            let Some(mut b) = saved else {
                return Ok(failure(1639));
            };
            if b.status != 3 {
                return Ok(failure(1643));
            }
            if r.is_ready && !nearby(s, p, &b, self.range) {
                return Ok(failure(1625));
            }
            b.members.insert(p.player.uid, r.is_ready);
            self.relay(tx, t, &mut b, out, false, prior).await?;
            return Ok(failure(1));
        }
        let r = pb::MpBeaconActionReq::decode(q.body.clone())?;
        let bad = |code| {
            bytes(pb::MpBeaconActionRsp {
                status: code,
                team_id: id,
                ..Default::default()
            })
        };
        if p.player.uid != t.2 as u32 {
            return Ok(failure(1609));
        }
        let pickup = r.action == 2 && r.position.is_none();
        let room = s.location(p);
        let mut b = if r.action == 1 || pickup {
            if r.action == 1 && saved.as_ref().is_some_and(|v| v.status == 1) {
                return Ok(bad(1624));
            }
            let Some((9999, channel)) = room else {
                return Ok(bad(1632));
            };
            if s.dungeon(p).is_some() {
                return Ok(bad(1632));
            }
            saved.unwrap_or(pb::MpBeacon {
                scene_id: 9999,
                channel_label: channel,
                ..Default::default()
            })
        } else if !matches!(r.action, 2..=4) {
            return Ok(bad(3));
        } else if let Some(b) = saved {
            b
        } else {
            if matches!(r.action, 2 | 3) {
                out.late.push((2424, local_clear(p)));
            }
            return Ok(bad(1639));
        };
        let remove = r.action == 3;
        match r.action {
            1 | 2 => {
                if room != Some((b.scene_id, b.channel_label)) {
                    return Ok(bad(1638));
                }
                if pickup {
                    if b.status == 3 {
                        return Ok(bad(1638));
                    }
                    if b.status == 1 && !nearby(s, p, &b, self.range) {
                        return Ok(bad(1625));
                    }
                    let lead = s
                        .actor_snapshot(p)
                        .and_then(|v| v.team?.char1)
                        .context("missing team leader")?;
                    b.position = lead.pos;
                    b.rotation = lead.rot;
                    b.status = 2;
                } else {
                    if r.position.is_none() {
                        return Ok(bad(3));
                    }
                    b.position = r.position;
                    b.rotation = Some(r.rotation.unwrap_or_default());
                    if !nearby(s, p, &b, self.range) {
                        return Ok(bad(1625));
                    }
                    b.status = 1
                }
                b.members.clear();
            }
            4 => {
                if b.status != 1 {
                    return Ok(bad(1642));
                }
                if !nearby(s, p, &b, self.range) {
                    return Ok(bad(1625));
                }
                let mode = self
                    .mode(t.3 as u32, t.4 as u32)
                    .context("missing team mode")?;
                let trade =
                    crate::economy::payments::Trade::load(tx, t.2, &[i64::from(mode.currency)])
                        .await?;
                if trade.balance(mode.currency) < mode.cost {
                    return Ok(bad(if mode.currency == 11 { 827 } else { 13 }));
                }
                b.status = 3;
            }
            _ => {}
        }
        self.relay(tx, t, &mut b, out, remove, prior).await?;
        Ok(bytes(pb::MpBeaconActionRsp {
            status: 1,
            team_id: id,
            beacon: Some(b),
        }))
    }
}
