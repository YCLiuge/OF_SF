use super::*;
pub(super) struct Visit {
    pub did: u32,
    pub home: pb::ScenePlayer,
}
impl Scene {
    pub fn publish_life(&self, p: &Peer, scope: i64, down: &[i64]) -> io::Result<()> {
        let entry = self.entry(p)?;
        let c = entry.cursor.lock().unwrap();
        let (_, room) = c.location.as_ref().ok_or_else(gone)?;
        let mut r = room.lock().unwrap();
        let owner = r.members.get_mut(&p.player.uid).ok_or_else(gone)?;
        let mut view = owner.view.clone();
        if let Some(team) = &mut view.team {
            crate::dungeon::life::apply(team, down);
        }
        if scope >= 0 {
            owner.view = view.clone();
        }
        let wire = presence(p.player.uid, 8, Some(view.clone()));
        let compatible = if crate::profile::roster::scene_player(&mut view) {
            presence(p.player.uid, 8, Some(view))
        } else {
            wire.clone()
        };
        for m in r
            .members
            .values()
            .filter(|m| m.peer.room_team() == p.room_team())
        {
            offer(&m.peer, 1208, if m.restored { &wire } else { &compatible });
        }
        Ok(())
    }
    pub fn dungeon(&self, p: &Peer) -> Option<u32> {
        self.entry(p)
            .ok()?
            .cursor
            .lock()
            .unwrap()
            .instance
            .as_ref()
            .map(|v| v.did)
    }
    pub fn dungeon_lead(&self, p: &Peer) -> Option<pb::SceneCharacter> {
        let entry = self.entry(p).ok()?;
        let c = entry.cursor.lock().unwrap();
        c.instance.as_ref()?;
        let (_, room) = c.location.as_ref()?;
        let r = room.lock().unwrap();
        r.members
            .get(&p.player.uid)?
            .view
            .team
            .as_ref()?
            .char1
            .clone()
    }
    pub fn start_instance(&self, p: &Peer, did: u32, team: pb::SceneTeam) -> io::Result<()> {
        *p.active_flag.lock().unwrap() = None;
        let entry = self.entry(p)?;
        let mut c = entry.cursor.lock().unwrap();
        let (key, old) = c.location.clone().ok_or_else(gone)?;
        if c.instance.is_some() {
            let mut room = old.lock().unwrap();
            let m = room.members.get_mut(&p.player.uid).ok_or_else(gone)?;
            m.view.team = Some(team);
            return Ok(());
        }
        let home = self.detach(key, &old, p, false).ok_or_else(gone)?;
        let mut view = home.clone();
        view.team = Some(team);
        let mut room = Room::default();
        c.room_access = self.mod_revision();
        room.members.insert(
            p.player.uid,
            Member {
                peer: p.clone(),
                mod_generation: c.room_access,
                restored: crate::profile::roster::restored(&p.resource_version),
                view,
                seat: None,
                mount: None,
                last_record: None,
            },
        );
        c.instance = Some(Visit { did, home });
        c.location = Some((key, Arc::new(Mutex::new(room))));
        if c.mod_consent.is_some() {
            self.mod_access_changed();
        }
        Ok(())
    }
    pub fn end_instance(&self, p: &Peer) -> io::Result<()> {
        let entry = self.entry(p)?;
        let mut c = entry.cursor.lock().unwrap();
        let key = c.location.as_ref().ok_or_else(gone)?.0;
        if let Some(v) = c.instance.take() {
            self.attach(p, &mut c, key, v.home, None)?
        } else if let Some((_, room)) = &c.location {
            send_snapshot(&room.lock().unwrap(), key, p, &c)?;
        }
        Ok(())
    }
    pub fn update_dungeon(&self, p: &Peer, data: pb::DungeonData) {
        if let Ok(entry) = self.entry(p) {
            entry
                .cursor
                .lock()
                .unwrap()
                .dungeons
                .insert(data.dungeon_id, data);
        }
    }
}
