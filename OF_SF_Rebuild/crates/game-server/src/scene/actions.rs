//! National plaza interactions. The room owns transient gestures and participant state.
mod camp;
mod catalog;
mod gestures;
mod pairs;
mod study;
use super::*;
use crate::economy::payments::{pay, Receipt};
use anyhow::{Context, Result};
pub(crate) use catalog::load as load_role_catalog;
use catalog::rules;
use prost::Message;
use sqlx::{PgPool, Postgres, Transaction};
use std::{collections::BTreeSet, path::Path, time::Instant};
type Tx<'a> = Transaction<'a, Postgres>;
type Roll = (Instant, pb::Vector3, u32, u32);
#[derive(Default)]
pub(super) struct RoomActions {
    invites: HashMap<u32, Arc<pairs::Invitation>>,
    active: HashMap<u32, pairs::ActivePair>,
    kept_digest: HashMap<u32, [u8; 32]>,
    last_removal: HashMap<u32, [u8; 32]>,
    stale_clips: HashMap<u32, BTreeSet<u32>>,
    stopped: std::collections::HashSet<u32>,
    teachers: HashMap<u32, (u32, i64)>,
    claps: BTreeMap<u32, (pb::Vector3, pb::Vector3)>,
    rolls: BTreeMap<u32, Roll>,
}
pub(super) fn depart(room: &mut Room, uid: u32) {
    pairs::cancel(room, uid);
    room.actions.teachers.remove(&uid);
    room.actions.claps.remove(&uid);
    room.actions.rolls.remove(&uid);
    room.actions.last_removal.remove(&uid);
    room.actions.kept_digest.remove(&uid);
    room.actions.stale_clips.remove(&uid);
    room.actions.stopped.remove(&uid);
    if let Some(member) = room.members.get_mut(&uid) {
        member.view.status = None;
    }
}
pub(crate) use camp::{run_timers, snapshot};
pub(crate) use gestures::Memory;
pub(super) use pairs::enter_pairs;
pub(crate) use study::{enroll, login_notice};
pub(crate) async fn load(db: &PgPool, root: &Path) -> Result<()> {
    catalog::load(root)?;
    sqlx::raw_sql(include_str!("actions/schema.sql"))
        .execute(db)
        .await?;
    camp::load(db).await
}
fn stamp() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64
}
fn distance(a: pb::Vector3, b: pb::Vector3) -> f64 {
    [(a.x, b.x), (a.y, b.y), (a.z, b.z)]
        .iter()
        .map(|&(x, y)| (f64::from(x) - f64::from(y)).powi(2))
        .sum()
}
fn lead(m: &Member) -> Option<pb::Vector3> {
    Some(
        m.view
            .team
            .as_ref()?
            .char1
            .as_ref()?
            .pos
            .unwrap_or_default(),
    )
}
// Action notices are shared by a room. Resolve database IDs to wire IDs once,
// including for the two roster views an instrument change can require.
fn shared_notice(id: u32, body: Bytes) -> Option<crate::network::Broadcast> {
    crate::network::Broadcast::new(id, body)
        .inspect_err(|error| eprintln!("could not encode scene action notice {id}: {error}"))
        .ok()
}
fn emit(room: &Room, team: u32, id: u32, event: impl Message) {
    let Some(notice) = shared_notice(id, wire(event)) else {
        return;
    };
    let mut recipients = 0;
    for m in room.members.values().filter(|m| m.peer.room_team() == team) {
        notice.offer(&m.peer);
        recipients += 1;
    }
    if let Some((&shard, _)) = room.members.first_key_value() {
        crate::telemetry::room_fanout(shard, id, recipients);
    }
}
fn reply(p: &Peer, q: &Packet, body: impl Message) -> Result<()> {
    p.send(q.msg_id + 1, q.packet_id, wire(body))?;
    Ok(())
}
fn status(code: i32) -> pb::SendActionRsp {
    pb::SendActionRsp { status: code }
}
fn actor_notice(room: &Room, p: &Peer) {
    if let Some(m) = room.members.get(&p.player.uid) {
        let team = p.room_team();
        let kind = pb::SceneActionType::UpdateMusicalItem as i32;
        let make_notice = |view| shared_notice(1208, presence(p.player.uid, kind, Some(view)));
        let Some(notice) = make_notice(m.view.clone()) else {
            return;
        };
        let mut legacy = None;
        let recipients = room.members.values().filter(|m| m.peer.room_team() == team);
        if recipients.clone().any(|dest| !dest.restored) {
            let mut view = m.view.clone();
            if crate::profile::roster::scene_player(&mut view) {
                let Some(projected) = make_notice(view) else {
                    return;
                };
                legacy = Some(projected);
            }
        }
        for dest in recipients {
            let view = if dest.restored {
                &notice
            } else {
                legacy.as_ref().unwrap_or(&notice)
            };
            view.offer(&dest.peer);
        }
    }
}
struct Here {
    key: Key,
    room: RoomRef,
    regular: bool,
}
fn here(s: &Scene, p: &Peer) -> Result<Here> {
    let e = s.entry(p)?;
    let cursor = e.cursor.lock().unwrap();
    let (key, room) = cursor
        .location
        .as_ref()
        .context("plaza interaction before scene entry")?;
    Ok(Here {
        key: *key,
        room: room.clone(),
        regular: cursor.instance.is_none() && p.room_team() == 0,
    })
}

pub(crate) async fn handle(db: &PgPool, s: &Scene, p: &Peer, q: &Packet) -> Result<()> {
    let h = here(s, p)?;
    let uid = p.player.uid;
    match q.msg_id {
        1911 => {
            let id = pb::PopEmojiReq::decode(q.body.clone())?.emoji_id;
            let ok = rules().emojis.contains(&id);
            if ok {
                emit(
                    &h.room.lock().unwrap(),
                    p.room_team(),
                    1910,
                    pb::PopEmojiNotice {
                        status: 1,
                        emoji_id: id,
                        from_player_id: uid,
                    },
                );
            }
            reply(p, q, status(if ok { 1 } else { 12 }))
        }
        1919 => pairs::playback(p, q, &h),
        2671 => {
            let v = pb::ChangeMusicalItemReq::decode(q.body.clone())?;
            let instance = v.musical_item_instance_id;
            if !(0..=1).contains(&v.source) || instance < 0 {
                return reply(p, q, status(3));
            }
            let template = if instance == 0 {
                0
            } else if v.source == 1 {
                if !crate::housing::furniture_scene(h.key.0) || !h.regular {
                    return reply(p, q, status(1706));
                }
                sqlx::query_scalar::<_, i64>(
                    "SELECT item FROM of_native_home_furniture WHERE room=$1 AND fid=$2",
                )
                .bind(crate::housing::furniture_room(h.key))
                .bind(instance)
                .fetch_optional(db)
                .await?
                .unwrap_or(0) as u32
            } else {
                let rows:Vec<(bool,Vec<u8>)>=sqlx::query_as("SELECT instance,payload FROM of_native_econ_inventory WHERE uid=$1 AND item_key=$2 ORDER BY instance DESC").bind(i64::from(uid)).bind(instance).fetch_all(db).await?;
                let mut found = 0;
                for (instance, raw) in rows {
                    if let Some(m) = pb::ItemDetail::decode(raw.as_slice())?.main_item {
                        if instance
                            || matches!(m.item,Some(pb::item_info::Item::BaseItem(b)) if b.num>0)
                        {
                            found = m.item_id;
                            break;
                        }
                    }
                }
                found
            };
            if instance != 0 && !rules().instruments.contains(&template) {
                return reply(p, q, status(1706));
            }
            let mut r = h.room.lock().unwrap();
            let a = &mut r.members.get_mut(&uid).context("departed musician")?.view;
            if (
                a.musical_item_id,
                a.musical_item_source,
                a.musical_item_instance_id,
            ) != (template, v.source, instance)
            {
                a.musical_item_id = template;
                a.musical_item_source = v.source;
                a.musical_item_instance_id = instance;
                a.playing_music_note = None;
                actor_notice(&r, p)
            }
            reply(
                p,
                q,
                pb::ChangeMusicalItemRsp {
                    status: 1,
                    source: v.source,
                    musical_item_instance_id: instance,
                    musical_item_id: template,
                },
            )
        }
        2673 => {
            let v = pb::PlayMusicNoteReq::decode(q.body.clone())?;
            let note = v.music_note_id;
            if note != 0 && !rules().notes.contains(&note) {
                return reply(p, q, status(12));
            }
            let mut r = h.room.lock().unwrap();
            let a = &r.members.get(&uid).context("departed musician")?.view;
            if note != 0 && a.musical_item_id == 0 {
                return reply(p, q, status(3));
            }
            let when = if v.join_player_id != 0 && v.join_player_id != uid {
                let Some(n) = r
                    .members
                    .get(&v.join_player_id)
                    .filter(|m| m.peer.room_team() == p.room_team())
                    .and_then(|m| m.view.playing_music_note)
                    .filter(|n| n.music_note_id == note)
                else {
                    return reply(p, q, status(3));
                };
                n.start_time
            } else {
                stamp()
            };
            let next = (note != 0).then_some(pb::PlayingMusicNote {
                music_note_id: note,
                start_time: when,
            });
            let playing = &mut r.members.get_mut(&uid).unwrap().view.playing_music_note;
            if *playing != next {
                *playing = next;
                actor_notice(&r, p);
            }
            reply(
                p,
                q,
                pb::PlayMusicNoteRsp {
                    status: 1,
                    player_id: uid,
                    music_note_id: note,
                    start_time: when,
                },
            )
        }
        1913 | 1923 => camp::handle(db, p, q, &h).await,
        1967 | 2209 => study::handle(db, p, q, &h).await,
        1977 | 1999 | 2003 => gestures::handle(db, p, q, &h).await,
        _ => anyhow::bail!("unknown plaza action"),
    }
}
