//! National plaza interactions. The room owns transient gestures and participant state.
mod camp;
mod catalog;
mod gestures;
mod study;
use super::*;
use crate::economy::payments::{pay, Receipt};
use anyhow::{Context, Result};
use catalog::rules;
pub(crate) use catalog::load as load_role_catalog;
use prost::Message;
use sqlx::{PgPool, Postgres, Transaction};
use std::{collections::BTreeSet, path::Path, time::Instant};
type Tx<'a> = Transaction<'a, Postgres>;
type Roll = (Instant, pb::Vector3, u32, u32);
#[derive(Default)]
pub(super) struct RoomActions {
    invites: HashMap<u32, (u32, i64)>,
    teachers: HashMap<u32, (u32, i64)>,
    claps: BTreeMap<u32, (pb::Vector3, pb::Vector3)>,
    rolls: BTreeMap<u32, Roll>,
}
impl RoomActions {
    pub(super) fn leave(&mut self, id: u32) {
        self.invites.remove(&id);
        self.teachers.remove(&id);
        self.claps.remove(&id);
        self.rolls.remove(&id);
    }
}
pub(crate) use camp::{run_timers, snapshot};
pub(crate) use gestures::Memory;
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
fn emit(room: &Room, team: u32, id: u32, event: impl Message) {
    let body = wire(event);
    for m in room.members.values().filter(|m| m.peer.room_team() == team) {
        offer(&m.peer, id, &body)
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
        let body = presence(
            p.player.uid,
            pb::SceneActionType::UpdateMusicalItem as i32,
            Some(m.view.clone()),
        );
        let mut old = m.view.clone();
        let older = if crate::profile::roster::scene_player(&mut old) {
            presence(
                p.player.uid,
                pb::SceneActionType::UpdateMusicalItem as i32,
                Some(old),
            )
        } else {
            body.clone()
        };
        for dest in room
            .members
            .values()
            .filter(|m| m.peer.room_team() == p.room_team())
        {
            offer(&dest.peer, 1208, if dest.restored { &body } else { &older });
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
        1919 => {
            let v = pb::SceneInterActionPlayStatusReq::decode(q.body.clone())?;
            let id = v.action_status.map_or(0, |a| a.id);
            let mut r = h.room.lock().unwrap();
            let actor = &mut r.members.get_mut(&uid).context("departed actor")?.view;
            if !(0..=3).contains(&v.push_type) || (v.push_type == 2 && id == 0) {
                return reply(p, q, status(3));
            }
            if v.push_type == 2 {
                actor.status = v.action_status;
            } else if v.push_type == 3 && (id == 0 || actor.status.is_some_and(|a| a.id == id)) {
                actor.status = None;
            }
            reply(p, q, status(1))?;
            emit(
                &r,
                p.room_team(),
                1922,
                pb::SceneInterActionPlayStatusNotice {
                    status: 1,
                    player_id: uid,
                    push_type: v.push_type,
                    action_status: Some(v.action_status.unwrap_or_default()),
                },
            );
            Ok(())
        }
        2671 => {
            let v = pb::ChangeMusicalItemReq::decode(q.body.clone())?;
            let instance = v.musical_item_instance_id;
            if !(0..=1).contains(&v.source) || instance < 0 {
                return reply(p, q, status(3));
            }
            let template = if instance == 0 {
                0
            } else if v.source == 1 {
                if h.key.0 != 9999 || !h.regular {
                    return reply(p, q, status(1706));
                }
                sqlx::query_scalar::<_, i64>(
                    "SELECT item FROM of_native_home_furniture WHERE room=$1 AND fid=$2",
                )
                .bind(i64::from(h.key.1))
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
            r.members.get_mut(&uid).unwrap().view.playing_music_note =
                (note != 0).then_some(pb::PlayingMusicNote {
                    music_note_id: note,
                    start_time: when,
                });
            actor_notice(&r, p);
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
