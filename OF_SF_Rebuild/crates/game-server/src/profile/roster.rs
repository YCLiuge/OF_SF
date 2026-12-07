//! Render the original PC's nine restored characters for clients with older resources.
use crate::proto as pb;
use prost::{
    bytes::Bytes,
    encoding::{decode_key, decode_varint, skip_field, WireType},
};

pub fn restored(label: &str) -> bool {
    let b = label.as_bytes();
    if b.len() != 19
        || !b.iter().enumerate().all(|(i, c)| {
            if matches!(i, 4 | 7 | 10 | 13 | 16) {
                *c == b'-'
            } else {
                c.is_ascii_digit()
            }
        })
    {
        return false;
    }
    let year = label[..4].parse::<u16>().expect("four ASCII digits");
    [4600, 4800, 5000, 6000, 6200]
        .iter()
        .any(|&y| (y..=y + 136).contains(&year))
}
// (retail donor, retail hat, hair, clothes), from national Character.json.
fn model(id: u32) -> Option<(u32, u32, u32, u32)> {
    Some(match id {
        102003 => (102001, 4012011, 4012012, 4012013),
        102004 => (102002, 4012021, 4012022, 4012023),
        103001 => (103002, 0, 4013022, 4013023),
        202003 | 202004 => (202001, 4022011, 4022012, 4022013),
        302001 => (302003, 4032031, 4032032, 4032033),
        402001 => (402002, 0, 4042022, 4042023),
        403003 | 403004 => (403001, 0, 4043012, 4043013),
        _ => return None,
    })
}
pub fn hidden(id: u32) -> bool {
    model(id).is_some()
}
pub fn main_view(main: &mut pb::PlayerMainDataRsp, label: &str) {
    if restored(label) {
        return;
    }
    main.characters.retain(|c| model(c.character_id).is_none());
    if let Some(t) = &mut main.team {
        let slots = [t.char1, t.char2, t.char3];
        if slots.iter().any(|&id| model(id).is_some()) {
            let mut visible = slots
                .into_iter()
                .filter(|&id| id != 0 && model(id).is_none());
            t.char1 = visible.next().unwrap_or(101001);
            t.char2 = visible.next().unwrap_or(0);
            t.char3 = visible.next().unwrap_or(0);
        }
    }
}
fn outfit(id: &mut u32, out: &mut Option<pb::SceneCharacterOutfitPreset>) -> bool {
    let Some((new, hat, hair, clothes)) = model(*id) else {
        return false;
    };
    *id = new;
    *out = Some(pb::SceneCharacterOutfitPreset {
        hat,
        hair,
        clothes,
        ..Default::default()
    });
    true
}
pub fn scene_player(view: &mut pb::ScenePlayer) -> bool {
    let mut changed = false;
    if let Some(t) = &mut view.team {
        for m in [&mut t.char1, &mut t.char2, &mut t.char3]
            .into_iter()
            .flatten()
        {
            changed |= outfit(&mut m.char_id, &mut m.outfit_preset);
        }
    }
    changed
}
pub fn residents(actors: &mut [pb::ScenePlacedCharacter]) {
    for a in actors {
        outfit(&mut a.character_id, &mut a.outfit_preset);
    }
}
/// Project only canonical IDs, preserving every unknown protobuf field and byte order.
/// All nine IDs and donors fit three varint octets. Retain a sender's padded encoding too.
pub fn movement(raw: &Bytes) -> Result<Option<Bytes>, prost::DecodeError> {
    let mut output: Option<Vec<u8>> = None;
    let mut record = &raw[..];
    while !record.is_empty() {
        let (tag, kind) = decode_key(&mut record)?;
        if (tag, kind) != (1, WireType::LengthDelimited) {
            skip_field(kind, tag, &mut record, Default::default())?;
            continue;
        }
        let n = usize::try_from(decode_varint(&mut record)?)
            .map_err(|_| prost::DecodeError::new("actor length"))?;
        let offset = raw.len() - record.len();
        let Some((mut actor, rest)) = record.split_at_checked(n) else {
            return Err(prost::DecodeError::new("short actor"));
        };
        record = rest;
        while !actor.is_empty() {
            let (tag, kind) = decode_key(&mut actor)?;
            if (tag, kind) != (1, WireType::Varint) {
                skip_field(kind, tag, &mut actor, Default::default())?;
                continue;
            }
            let start = offset + n - actor.len();
            let id = decode_varint(&mut actor)? as u32;
            if let Some((mut donor, ..)) = model(id) {
                let end = offset + n - actor.len();
                let out = output.get_or_insert_with(|| raw.to_vec());
                for (i, b) in out[start..end].iter_mut().enumerate() {
                    *b = (donor as u8 & 127) | if start + i + 1 < end { 128 } else { 0 };
                    donor >>= 7
                }
            }
        }
    }
    Ok(output.map(Into::into))
}
