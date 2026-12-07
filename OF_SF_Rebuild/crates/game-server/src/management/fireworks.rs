use super::calendar::{self, DATA};
use crate::{economy::calendar::parse, network::Peer, proto as pb};
use prost::Message;
use serde_json::Value;
use std::{
    io,
    sync::atomic::{AtomicI64, Ordering},
};
static NEXT: AtomicI64 = AtomicI64::new(0);
// A single atomic publishes both ends of the window. Only an active show needs an
// epoch time, which is within the client's uint32 calendar (through 2099).
static SHOW: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
pub(super) fn changed() {
    NEXT.store(0, Ordering::Release)
}
fn schedule(t: i64) -> Option<(i64, i64)> {
    let config = calendar::policy();
    let custom = &config["fireworks"];
    if custom["mode"] == "disabled" {
        return None;
    }
    let day = t.div_euclid(86400) * 86400;
    if custom["mode"] == "daily" {
        let hhmm = custom["start"].as_str()?;
        let (h, m) = hhmm.split_once(':')?;
        let mut start = day + h.parse::<i64>().ok()? * 3600 + m.parse::<i64>().ok()? * 60;
        if start > t {
            start -= 86400
        }
        let end = start + custom["minutes"].as_i64()? * 60;
        return (t < end).then_some((start, end));
    }
    let start = day + DATA["fireworks_hours"][0].as_i64()? * 3600;
    if !(start..start + 600).contains(&t) {
        return None;
    }
    let dates = |v: &Value| {
        let s = parse(v["opens_at"].as_str()?)?;
        let e = parse(v["closes_at"].as_str()?)?;
        (s <= t && t <= e).then_some((s, e))
    };
    let mut window = None;
    let plaza = &config["plaza"];
    let live_plaza = dates(plaza);
    let stock = calendar::entries(&super::configuration::STATS["events.catalog"]["events"]);
    for id in calendar::entries(&DATA["sakura"]) {
        let Some(model) = stock.iter().find(|v| v["id"] == *id) else {
            continue;
        };
        let custom = calendar::entries(&config["events"])
            .iter()
            .find(|v| v["id"] == *id);
        let interval = if let Some(r) = custom {
            if r["enabled"] != true {
                None
            } else {
                let mut row = model.clone();
                for k in ["opens_at", "closes_at"] {
                    if !r[k].is_null() {
                        row[k] = r[k].clone();
                    }
                }
                dates(&row)
            }
        } else if live_plaza.is_some() {
            live_plaza.filter(|_| calendar::entries(&plaza["activities"]).contains(id))
        } else if config["mode"] == "permanent" {
            Some((start, start + 600))
        } else {
            calendar::series(&DATA["activity_series"]["sakura"], t)
                .into_iter()
                .find(|(key, s, e)| Some(u64::from(*key)) == id.as_u64() && *s <= t && t <= *e)
                .map(|(_, s, e)| (s, e))
                .or_else(|| dates(model))
        };
        if interval.is_some() {
            window = interval;
            break;
        }
    }
    let (s, e) = window.or_else(|| {
        if let Some(w) = live_plaza {
            return calendar::entries(&DATA["sakura_themes"])
                .contains(&plaza["theme"])
                .then_some(w);
        }
        calendar::series(&DATA["themes"], t)
            .into_iter()
            .find(|(id, s, e)| {
                calendar::entries(&DATA["sakura_themes"])
                    .iter()
                    .any(|v| v.as_u64() == Some(u64::from(*id)))
                    && *s <= t
                    && t <= *e
            })
            .map(|(_, s, e)| (s, e))
    })?;
    let first = start.max(s);
    let last = (start + 600).min(e + 1);
    (first < last).then_some((first, last))
}
fn current(t: i64) -> Option<pb::FireworksInfo> {
    let next = NEXT.load(Ordering::Acquire);
    if t >= next
        && NEXT
            .compare_exchange(next, t + 1, Ordering::AcqRel, Ordering::Relaxed)
            .is_ok()
    {
        let (start, end) = schedule(t).unwrap_or((0, 0));
        SHOW.store(
            ((start as u64) << 32) | ((end - start) as u32 as u64),
            Ordering::Release,
        );
    }
    let window = SHOW.load(Ordering::Acquire);
    let start = (window >> 32) as i64;
    let end = start + i64::from(window as u32);
    (start <= t && t < end).then_some(pb::FireworksInfo {
        fireworks_id: 10000,
        fireworks_start_time: start - 28800,
        fireworks_duration_time: (end - start) as u32,
    })
}
pub(crate) fn snapshot(
    peer: &Peer,
    key: (u32, u32),
    instance: bool,
    time: u32,
) -> (Option<pb::FireworksInfo>, u32) {
    let instance=instance || peer.room_team()!=0;
    let now = calendar::now();
    let rules = super::rules::active();
    let mut info = None;
    if !instance && key.0 == 9999 && (rules.public_min..=rules.public_max).contains(&key.1) {
        info = current(now)
    }
    let signature = info.as_ref().map_or(0, |i| {
        // Room IDs are 32-bit. Distinct start times on a room are a day apart,
        // and the longest show is 600 s, so the end identifies length edits too.
        (u64::from(key.1) << 32)
            | ((i.fireworks_start_time + i64::from(i.fireworks_duration_time)) as u32 as u64)
    });
    peer.fireworks_show.store(signature, Ordering::Relaxed);
    let seconds = info.as_ref().map_or(time, |i| {
        ((DATA["fireworks_hours"][1].as_i64().unwrap_or(20) * 3600
            + (now - 28800 - i.fireworks_start_time) * 50)
            .rem_euclid(86400)) as u32
    });
    (info, seconds)
}
pub(crate) fn tick(peer: &Peer, scene: &crate::scene::Scene) -> io::Result<()> {
    let old = peer.fireworks_show.load(Ordering::Relaxed);
    if old == 0 && current(calendar::now()).is_none() {
        return Ok(());
    }
    let Some(key) = scene.location(peer) else {
        return Ok(());
    };
    let (info, tod) = snapshot(
        peer,
        key,
        scene.dungeon(peer).is_some() || peer.room_team()!=0,
        crate::scene::tod(),
    );
    if peer.fireworks_show.load(Ordering::Relaxed) != old {
        let event = pb::ServerSceneSyncDataNotice {
            status: 1,
            data: vec![pb::ServerSceneSyncData {
                player_id: 0,
                server_data: vec![pb::SceneServerData {
                    action_type: 20,
                    tod_time: tod,
                    ..Default::default()
                }],
            }],
        };
        peer.send(1208, 0, event.encode_to_vec().into())?;
        if let Some(i) = info {
            peer.send(
                2160,
                0,
                pb::FireworksStartNotice {
                    status: 1,
                    fireworks_info: Some(i),
                }
                .encode_to_vec()
                .into(),
            )?
        }
    }
    Ok(())
}
