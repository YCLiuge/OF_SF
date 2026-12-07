use super::*;
impl Scene {
    pub(super) fn existing_room(&self, key: Key) -> Option<RoomRef> {
        self.rooms[shard(key)].lock().unwrap().get(&key).cloned()
    }
    pub fn clear_house(&self, key: Key) {
        if let Some(room) = self.existing_room(key) {
            room.lock().unwrap().garden = None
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
            .filter(|m| m.peer.generation == peer.generation)
        else {
            event.status = 3;
            return;
        };
        if actor.seat.is_some() && actor.seat != loc {
            event.status = if event.is_sit { 582 } else { 3 };
            return;
        }
        if event.is_sit && r.members.iter().any(|(&id, m)| id != uid && m.seat == loc) {
            event.status = 581;
            return;
        }
        r.members.get_mut(&uid).unwrap().seat = if event.is_sit { loc } else { None };
        let bytes = wire(*event);
        for (&id, m) in &r.members {
            if id != uid {
                offer(&m.peer, 1802, &bytes)
            }
        }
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
                    Some(wire(pb::SceneSitChairRsp {
                        status: 1,
                        chair_id,
                        seat_id,
                        player_id: m.peer.player.uid,
                        is_sit: false,
                    }))
                })
                .collect();
            for e in events {
                for m in r.members.values() {
                    offer(&m.peer, 1802, &e)
                }
            }
        }
    }
}
