use super::*;
use messages::{ActorRecord, MotionFrame, MovementActor, MovementNotice, Record, RecordReq};

impl Scene {
    pub(super) fn record(&self, peer: &Peer, body: &Bytes) -> io::Result<()> {
        let raw = RecordReq::decode(body.clone()).map_err(bad)?.data;
        let record = Record::decode(raw.clone()).map_err(bad)?;
        let entry = self.entry(peer)?;
        let cursor = entry.cursor.lock().unwrap();
        let (_, room) = cursor.location.as_ref().ok_or_else(gone)?;
        let mut room = room.lock().unwrap();
        let member = room.members.get_mut(&peer.player.uid).ok_or_else(gone)?;
        let lead = member
            .view
            .team
            .as_mut()
            .and_then(|t| t.char1.as_mut())
            .ok_or_else(gone)?;
        let mut may_need_projection = record.actors.len() > 1;
        for actor in record.actors {
            let actor = ActorRecord::decode(actor).map_err(bad)?;
            may_need_projection |= crate::profile::roster::hidden(actor.char_id);
            if actor.char_id != lead.char_id {
                continue;
            }
            let (mut position, mut rotation) = (actor.pos, actor.rot);
            // Batches can report the last genuine movement in an inner sample.
            for frame in actor.frames.into_iter().rev() {
                if position.is_some() && rotation.is_some() {
                    break;
                }
                let frame = MotionFrame::decode(frame).map_err(bad)?;
                if frame.kind == 1 && !frame.stationary {
                    if position.is_none() {
                        position = frame.pos;
                    }
                    if rotation.is_none() {
                        rotation = frame.rot;
                    }
                }
            }
            let position = position.map(pb::Vector3::decode).transpose().map_err(bad)?;
            let rotation = rotation.map(pb::Vector3::decode).transpose().map_err(bad)?;
            lead.pos = position.or(lead.pos);
            lead.rot = rotation.or(lead.rot);
            break;
        }
        // Keep the entire recorder body, including unfamiliar fields and tag order;
        // the outer actor ID is supplied exclusively by this authenticated socket.
        let projected = if may_need_projection && room.members.values().any(|m| !m.restored) {
            crate::profile::roster::movement(&raw).map_err(bad)?
        } else {
            None
        };
        let make_notice = |raw| {
            wire(MovementNotice {
                status: 1,
                data: wire(MovementActor {
                    player_id: peer.player.uid,
                    data: raw,
                }),
            })
        };
        let notice = crate::network::Broadcast::new(1206, make_notice(raw))?;
        let legacy = projected
            .map(|raw| crate::network::Broadcast::new(1206, make_notice(raw)))
            .transpose()?;
        for other in room.members.values() {
            let view = if other.restored {
                &notice
            } else {
                legacy.as_ref().unwrap_or(&notice)
            };
            view.offer(&other.peer);
        }
        Ok(())
    }
}
