use super::*;

fn announce(room: &Room, event: pb::SceneSitChairRsp, include_rider: bool) {
    let notice =
        crate::network::Broadcast::new(1802, wire(event)).expect("server-encoded chair notice");
    let mut recipients = 0;
    for (&uid, member) in &room.members {
        if member.peer.room_team() == 0 && (include_rider || uid != event.player_id) {
            notice.offer(&member.peer);
            recipients += 1;
        }
    }
    crate::telemetry::room_fanout(event.player_id, 1802, recipients);
}

pub(super) fn depart(room: &mut Room, uid: u32) {
    if let Some((chair_id, seat_id)) = room.members.get_mut(&uid).and_then(|m| m.seat.take()) {
        announce(
            room,
            pb::SceneSitChairRsp {
                status: 1,
                chair_id,
                seat_id,
                player_id: uid,
                is_sit: false,
            },
            true,
        );
    }
}

impl Scene {
    pub(super) fn existing_room(&self, key: Key) -> Option<RoomRef> {
        self.rooms[shard(key)].lock().unwrap().get(&key).cloned()
    }
    pub fn refresh_public_garden(&self, key: Key, data: Option<pb::SceneData>) {
        if let Some(room) = self.existing_room(key) {
            room.lock().unwrap().garden = data.map(Box::new)
        }
    }
    pub fn reclaim_public_garden(&self, key: Key, active: bool, owner: u32, removed: &[(pb::SceneGardenFurnitureRemoveNotice, u32)]) {
        let Some(room) = self.existing_room(key) else { return };
        let mut room = room.lock().unwrap();
        if !active {
            room.garden = None;
            return;
        }
        let Some(garden) = room.garden.as_mut().and_then(|data| data.scene_garden_data.as_mut()) else { return };
        garden.player_handing_furniture_info_map.retain(|_, preview| preview.player_id != owner);
        for (msg, points) in removed {
            garden.garden_furniture_info_map.remove(&msg.furniture_id);
            garden.furniture_player_map.remove(&msg.furniture_id);
            garden.other_player_furniture_info_map.remove(&msg.furniture_id);
            garden.furniture_current_point_num = garden.furniture_current_point_num.saturating_sub(*points);
        }
    }
    pub fn seat_used(&self, key: Key, handle: i64, seat: i32) -> bool {
        self.existing_room(key).is_some_and(|r| {
            r.lock()
                .unwrap()
                .members
                .values()
                .any(|m| m.seat == Some((handle, seat)))
        })
    }
    pub fn sit(&self, key: Key, peer: &Peer, event: &mut pb::SceneSitChairRsp) {
        let Some(room) = self.existing_room(key) else {
            event.status = 3;
            return;
        };
        let mut r = room.lock().unwrap();
        let uid = peer.player.uid;
        let loc = Some((event.chair_id, event.seat_id));
        let Some(actor) = r
            .members
            .get(&uid)
            .filter(|m| m.peer.generation == peer.generation && m.peer.room_team() == 0)
        else {
            event.status = 3;
            return;
        };
        if actor.seat.is_some() && actor.seat != loc {
            event.status = if event.is_sit { 582 } else { 3 };
            return;
        }
        let next = if event.is_sit { loc } else { None };
        if actor.seat == next {
            return;
        }
        if event.is_sit && r.members.iter().any(|(&id, m)| id != uid && m.seat == loc) {
            event.status = 581;
            return;
        }
        r.members.get_mut(&uid).unwrap().seat = next;
        announce(&r, *event, false);
    }
    pub fn vacate_chairs(&self, key: Key, handles: &[i64]) {
        if handles.is_empty() {
            return;
        }
        if let Some(room) = self.existing_room(key) {
            let mut r = room.lock().unwrap();
            let events: Vec<_> = r
                .members
                .values_mut()
                .filter_map(|m| {
                    let (chair_id, seat_id) = m.seat.filter(|(id, _)| handles.contains(id))?;
                    m.seat = None;
                    Some(pb::SceneSitChairRsp {
                        status: 1,
                        chair_id,
                        seat_id,
                        player_id: m.peer.player.uid,
                        is_sit: false,
                    })
                })
                .collect();
            for e in events {
                announce(&r, e, true);
            }
        }
    }
}
