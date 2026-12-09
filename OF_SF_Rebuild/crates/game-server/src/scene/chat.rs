use super::*;

// The in-memory live transcript is bounded per room/channel.
const HISTORY: usize = 100;

fn remember(history: &mut VecDeque<pb::ChatMsgData>, msg: pb::ChatMsgData) {
    if history.len() >= HISTORY {
        history.pop_front();
    }
    history.push_back(msg);
}
pub(super) fn emit_history(
    peer: &Peer,
    kind: i32,
    history: &VecDeque<pb::ChatMsgData>,
) -> io::Result<()> {
    peer.send(
        1938,
        0,
        wire(pb::ChatMsgRecordInitNotice {
            status: 1,
            r#type: kind,
            msg: history.iter().cloned().collect(),
        }),
    )
}
impl Scene {
    pub(super) fn chat_channel(&self, channel: u32, world: bool) -> Arc<Mutex<ChatChannel>> {
        (if world { &self.world } else { &self.nearby })[channel as usize % 64]
            .lock()
            .unwrap()
            .entry(channel)
            .or_default()
            .clone()
    }
    pub(super) fn unsubscribe(&self, peer: &Peer, channel: u32, world: bool) {
        let index = &(if world { &self.world } else { &self.nearby })[channel as usize % 64];
        let Some(wc) = index.lock().unwrap().get(&channel).cloned() else {
            return;
        };
        let mut members = wc.lock().unwrap();
        if members
            .members
            .get(&peer.player.uid)
            .is_some_and(|m| m.generation == peer.generation)
        {
            members.members.remove(&peer.player.uid);
        }
        let empty = members.members.is_empty();
        drop(members);
        if empty {
            let mut index = index.lock().unwrap();
            if Arc::strong_count(&wc) == 2
                && index.get(&channel).is_some_and(|c| Arc::ptr_eq(c, &wc))
            {
                index.remove(&channel);
            }
        }
    }
    pub(super) fn near_history(&self, peer: &Peer, cursor: &Cursor) -> io::Result<()> {
        let (key, _) = cursor.location.as_ref().ok_or_else(gone)?;
        let nearby = self.chat_channel(key.1, false);
        let mut nearby = nearby.lock().unwrap();
        nearby.members.insert(peer.player.uid, peer.clone());
        emit_history(peer, 0, &nearby.history)
    }
    pub(super) fn chat_join(&self, peer: &Peer, cursor: &Cursor, packet: u32) -> io::Result<()> {
        peer.send(
            1931,
            packet,
            wire(pb::ChangeChatChannelRsp {
                status: 1,
                channel_id: cursor.world,
            }),
        )?;
        self.near_history(peer, cursor)?;
        let wc = self.chat_channel(cursor.world, true);
        let mut world = wc.lock().unwrap();
        world.members.insert(peer.player.uid, peer.clone());
        emit_history(peer, 1, &world.history)
    }
    pub(super) fn chat_switch(&self, peer: &Peer, channel: u32, packet: u32) -> io::Result<()> {
        let entry = self.entry(peer)?;
        let mut cursor = entry.cursor.lock().unwrap();
        if !world_channel(channel) {
            return peer.send(
                1931,
                packet,
                wire(pb::ChangeChatChannelRsp {
                    status: pb::StatusCode::ChatChannelNotExist as i32,
                    channel_id: cursor.world,
                }),
            );
        }
        if cursor.world != channel {
            self.unsubscribe(peer, cursor.world, true);
        }
        cursor.world = channel;
        let world = self.chat_channel(channel, true);
        let mut world = world.lock().unwrap();
        world.members.insert(peer.player.uid, peer.clone());
        peer.send(
            1931,
            packet,
            wire(pb::ChangeChatChannelRsp {
                status: 1,
                channel_id: channel,
            }),
        )?;
        emit_history(peer, 1, &world.history)
    }
    pub(super) fn publish_chat(
        &self,
        peer: &Peer,
        packet_id: u32,
        kind: i32,
        target_uid: u32,
        mut msg: pb::ChatMsgData,
    ) -> io::Result<()> {
        let e = self.entry(peer)?;
        let cursor = e.cursor.lock().unwrap();
        emotes::display(&mut msg);
        let text = msg.text.clone();
        let notice = crate::network::Broadcast::new(1936, wire(pb::ChatMsgNotice {
            status: 1,
            r#type: kind,
            msg: Some(msg.clone()),
        }))?;
        match kind {
            0 | 1 => {
                let channel = if kind == 0 {
                    cursor.location.as_ref().ok_or_else(gone)?.0 .1
                } else {
                    cursor.world
                };
                let group = self.chat_channel(channel, kind == 1);
                let mut group = group.lock().unwrap();
                remember(&mut group.history, msg);
                let mut recipients = 0;
                for other in group.members.values() {
                    if other.player.uid != peer.player.uid {
                        notice.offer(other);
                        recipients += 1;
                    }
                }
                crate::telemetry::room_fanout(peer.player.uid, 1936, recipients);
            }
            _ => {
                // Do not take two cursor locks. Opposite DMs can run concurrently.
                drop(cursor);
                let target = self.players[target_uid as usize % 64]
                    .lock()
                    .unwrap()
                    .get(&target_uid)
                    .cloned();
                if let Some(target) = target {
                    let dest = target.cursor.lock().unwrap();
                    if let Some((_, room)) = &dest.location {
                        if let Some(other) = room.lock().unwrap().members.get(&target_uid) {
                            notice.offer(&other.peer);
                        }
                    }
                }
            }
        }
        peer.send(
            1934,
            packet_id,
            wire(pb::SendChatMsgRsp { status: 1, text }),
        )
    }
}
