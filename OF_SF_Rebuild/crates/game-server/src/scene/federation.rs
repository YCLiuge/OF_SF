//! Native WORLD/1 public presence. Home databases and gameplay sessions remain local.
mod actor;
mod bridge;
mod epoch;
mod local;
mod owner;
mod projection;

use super::{Key, Room, Scene};
use crate::runtime::Runtime;
use anyhow::{ensure, Context, Result};
pub(crate) use epoch::restore as restore_epochs;
pub(super) use projection::RemoteView;
use rebuild_world::{Topology, World};
use std::{collections::BTreeMap, path::Path, sync::Arc};
use tokio::{sync::watch, task::JoinHandle};

#[derive(Clone)]
struct Scope {
    channels: (u32, u32),
    stripes: BTreeMap<u32, (u32, u32)>,
}

impl Scope {
    fn assigned(topology: &Topology, node: &str, channels: (u32, u32)) -> Self {
        let stripes = topology
            .owners
            .iter()
            .filter_map(|(&scene, nodes)| {
                let index = nodes.iter().position(|name| name == node)?;
                Some((scene, (index as u32, nodes.len() as u32)))
            })
            .collect();
        Self { channels, stripes }
    }

    fn owns(&self, (scene, channel): Key) -> bool {
        (self.channels.0..=self.channels.1).contains(&channel)
            && self
                .stripes
                .get(&scene)
                .is_some_and(|&(i, n)| channel > 0 && (channel - 1) % n == i)
    }
}

impl Scene {
    pub(crate) fn owns_native_uid(&self, uid: u32) -> bool {
        self.federation_range
            .get()
            .is_none_or(|&(first, last)| (first..=last).contains(&crate::identities::wire_id(uid)))
    }

    fn capture(&self, scope: &Scope, local: &mut local::Roster) {
        local.start_scan();
        'scan: for shard in &self.rooms {
            let keys: Vec<_> = shard
                .lock()
                .unwrap()
                .keys()
                .filter(|k| scope.owns(**k))
                .copied()
                .collect();
            for key in keys {
                self.visit_room(key, |room| {
                    for member in room.members.values() {
                        if local.over_limit() {
                            break;
                        }
                        if !member.peer.is_disconnected() && member.peer.room_team() == 0 {
                            local.observe(key, &member.view);
                        }
                    }
                });
                if local.over_limit() {
                    break 'scan;
                }
            }
        }
        local.finish_scan();
    }

    fn visit_room(&self, key: Key, visit: impl FnOnce(&mut Room)) {
        let shard = &self.rooms[super::shard(key)];
        let room = shard.lock().unwrap().get(&key).cloned();
        let Some(room) = room else { return };
        let mut members = room.lock().unwrap();
        if !members.members.is_empty() {
            visit(&mut members);
        }
        // If the last member detached during this temporary strong reference,
        // reclaim the indexed room after releasing its membership lock.
        drop(members);
        if Arc::strong_count(&room) > 2 {
            return;
        }
        let mut index = shard.lock().unwrap();
        if Arc::strong_count(&room) == 2 && index.get(&key).is_some_and(|r| Arc::ptr_eq(r, &room)) {
            index.remove(&key);
        }
    }

    fn deliver(&self, previous: &projection::Rooms, next: &projection::Rooms) {
        for key in previous
            .keys()
            .filter(|k| !next.contains_key(k))
            .chain(next.keys())
        {
            let before = previous.get(key);
            let after = next.get(key);
            let same = |a: Option<&Arc<RemoteView>>, b: Option<&Arc<RemoteView>>| match (a, b) {
                (None, None) => true,
                (Some(a), Some(b)) => Arc::ptr_eq(a, b),
                _ => false,
            };
            // Prepare and encode deltas outside the gameplay room lock. An entrant
            // racing a room recreation can still need the whole current projection.
            let prepared = (!same(before, after))
                .then(|| projection::frames(before.map(Arc::as_ref), after.map(Arc::as_ref)));
            self.visit_room(*key, |room| {
                if same(room.remote.as_ref(), after) {
                    return;
                }
                let fallback;
                let frames = if same(room.remote.as_ref(), before) {
                    prepared.as_ref()
                } else {
                    fallback = projection::frames(room.remote.as_deref(), after.map(Arc::as_ref));
                    Some(&fallback)
                };
                if let Some(frames) = frames {
                    for member in room.members.values().filter(|m| m.peer.room_team() == 0) {
                        frames.offer(&member.peer, member.restored);
                    }
                }
                room.remote = after.cloned();
            });
        }
    }
}

pub(crate) async fn start(
    runtime: Arc<Runtime>,
    stop: watch::Receiver<bool>,
) -> Result<Vec<JoinHandle<Result<()>>>> {
    let Some(path) = std::env::var_os("OF_FEDERATION_CONFIG").filter(|s| !s.is_empty()) else {
        return Ok(Vec::new());
    };
    let world = World::load(Path::new(&path))?;
    let topology = &world.topology;
    let rules = crate::management::rules::active();
    let channels = (rules.public_min, rules.public_max);
    let range = topology.uid_ranges[&topology.node_id];
    ensure!(
        topology.owners.keys().all(|s| super::spawn(*s).is_some()),
        "unknown native scene in world topology"
    );
    ensure!(
        (range.0..=range.1).contains(&rules.uid_start)
            && topology
                .uid_ranges
                .values()
                .all(|(first, _)| *first > channels.1),
        "incompatible public channel or home UID range"
    );
    let db = &runtime.accounts.pool;
    let foreign:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM of_native_players WHERE coalesce(wire_id,uid) NOT BETWEEN $1 AND $2)")
        .bind(i64::from(range.0)).bind(i64::from(range.1)).fetch_one(db).await?;
    ensure!(!foreign, "existing native character outside home UID range");
    runtime
        .scene
        .federation_range
        .set(range)
        .ok()
        .context("world already started")?;
    let epoch = epoch::next(db, &topology.node_id).await?;
    let local = Arc::new(owner::Owner::new(
        topology.uid_ranges.clone(),
        Scope::assigned(topology, &topology.node_id, channels),
    ));
    let listener = local.clone();
    let mut tasks = vec![
        world
            .listen(
                Arc::new(move |node, body| listener.exchange(node, body)),
                stop.clone(),
            )
            .await?,
    ];
    for node in topology.uid_ranges.keys() {
        let scope = Scope::assigned(topology, node, channels);
        if !scope.stripes.is_empty() {
            let route = bridge::Route::new(
                runtime.clone(),
                world.clone(),
                local.clone(),
                node.clone(),
                scope,
                epoch,
            );
            tasks.push(tokio::spawn(route.run(stop.clone())));
        }
    }
    Ok(tasks)
}
