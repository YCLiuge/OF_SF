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
type Model = (u32, u32, u32, u32);
const CHARS_102: [Model; 2] = [
    (102001, 4012011, 4012012, 4012013),
    (102002, 4012021, 4012022, 4012023),
];
fn models(id: u32) -> &'static [Model] {
    match id {
        102003 => &CHARS_102,
        102004 => &[CHARS_102[1], CHARS_102[0]],
        103001 => &[(103002, 0, 4013022, 4013023)],
        202003 | 202004 => &[
            (202001, 4022011, 4022012, 4022013),
            (202002, 4022021, 4022022, 4022023),
        ],
        302001 => &[(302003, 4032031, 4032032, 4032033), (302002, 0, 4032022, 4032023)],
        402001 => &[(402002, 0, 4042022, 4042023), (402003, 0, 4042032, 4042033)],
        403003 | 403004 => &[(403001, 0, 4043012, 4043013), (403002, 4043021, 4043022, 4043023)],
        _ => &[],
    }
}
pub fn hidden(id: u32) -> bool {
    !models(id).is_empty()
}

pub(crate) fn retail_id(id: u32) -> u32 {
    models(id).first().map_or(id, |m| m.0)
}

pub fn main_view(main: &mut pb::PlayerMainDataRsp, label: &str) {
    if !restored(label) {
        main.characters.retain(|c| !hidden(c.character_id));
    }
    let owns = |id| main.characters.iter().any(|c| c.character_id == id);
    let team = main.team.get_or_insert_default();
    let slots = [team.char1, team.char2, team.char3];
    let invalid = slots[0] == 0
        || slots.iter().enumerate().any(|(index, &id)| {
            id != 0 && (!owns(id) || slots[..index].contains(&id))
        });
    if !invalid {
        return;
    }
    // Historic restore can leave its selected leader outside the loaded roster.
    // Keep the usable saved members and use the same repaired team for the
    // authenticating client and the scene actor derived from this response.
    let mut visible = [0; 3];
    let mut next = 0;
    for id in slots {
        if id != 0 && owns(id) && !visible[..next].contains(&id) {
            visible[next] = id;
            next += 1;
        }
    }
    if visible[0] == 0 {
        visible[0] = if owns(101001) {
            101001
        } else {
            main.characters.iter().map(|c| c.character_id).find(|&id| id != 0).unwrap_or(101001)
        };
    }
    *team = pb::Team { char1: visible[0], char2: visible[1], char3: visible[2] };
}
fn outfit(id: &mut u32, out: &mut Option<pb::SceneCharacterOutfitPreset>, (new, hat, hair, clothes): Model) {
    *id = new;
    *out = Some(pb::SceneCharacterOutfitPreset {
        hat,
        hair,
        clothes,
        ..Default::default()
    });
}

/// Assign unique retail IDs and give the rendered lead priority. If there
/// aren't enough same-weapon donors, old viewers omit a secondary slot.
pub(crate) struct LegacyTeam {
    source: [u32; 3],
    display: [u32; 3],
}

impl LegacyTeam {
    pub(crate) fn new(team: Option<&pb::SceneTeam>) -> Self {
        let source = team.map_or([0; 3], |t| {
            [&t.char1, &t.char2, &t.char3].map(|slot| slot.as_ref().map_or(0, |c| c.char_id))
        });
        let mut display = source.map(|id| if hidden(id) { 0 } else { id });
        for (slot, id) in source.into_iter().enumerate() {
            let choices = models(id);
            if let Some(candidate) = choices.iter().find(|c| !display.contains(&c.0)) {
                display[slot] = candidate.0;
            } else if slot == 0 {
                if let Some(candidate) = choices.first() {
                    if let Some(previous) = display.iter_mut().find(|id| **id == candidate.0) {
                        *previous = 0;
                    }
                    display[0] = candidate.0;
                }
            }
        }
        Self { source, display }
    }

    pub(crate) fn changes(&self) -> bool {
        self.source != self.display
    }

    fn recorder_id(&self, id: u32) -> Option<u32> {
        if let Some(slot) = self.source.iter().position(|&source| source == id) {
            return (self.display[slot] != 0).then_some(self.display[slot]);
        }
        (!hidden(id)).then_some(id)
    }
}

pub fn scene_player(view: &mut pb::ScenePlayer) -> bool {
    let Some(team) = &mut view.team else { return false };
    let projection = LegacyTeam::new(Some(team));
    for (slot, member) in [&mut team.char1, &mut team.char2, &mut team.char3].into_iter().enumerate() {
        let (source, visible) = (projection.source[slot], projection.display[slot]);
        if source == visible {
            continue;
        }
        if visible == 0 {
            *member = None;
        } else if let Some(c) = member {
            let donor = *models(source).iter().find(|m| m.0 == visible).expect("selected donor");
            outfit(&mut c.char_id, &mut c.outfit_preset, donor);
        }
    }
    projection.changes()
}

pub fn residents(actors: &mut [pb::ScenePlacedCharacter]) {
    for a in actors {
        if let Some(&model) = models(a.character_id).first() {
            outfit(&mut a.character_id, &mut a.outfit_preset, model);
        }
    }
}

/// Keep retained records byte-for-byte apart from their projected character ID.
/// All nine IDs and donors fit three varint octets, including padded encodings.
pub fn movement(raw: &Bytes, projection: &LegacyTeam) -> Result<Option<Bytes>, prost::DecodeError> {
    let mut output: Option<Vec<u8>> = None;
    let mut copied = 0;
    let mut record = &raw[..];
    while !record.is_empty() {
        let frame_start = raw.len() - record.len();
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
        let mut last_id = None;
        while !actor.is_empty() {
            let (tag, kind) = decode_key(&mut actor)?;
            if (tag, kind) != (1, WireType::Varint) {
                skip_field(kind, tag, &mut actor, Default::default())?;
                continue;
            }
            let start = offset + n - actor.len();
            let id = decode_varint(&mut actor)? as u32;
            last_id = Some((id, start, offset + n - actor.len()));
        }
        let Some((id, start, end)) = last_id else { continue };
        match projection.recorder_id(id) {
            Some(visible) if visible == id => {}
            Some(mut donor) => {
                let out = output.get_or_insert_with(|| Vec::with_capacity(raw.len()));
                out.extend_from_slice(&raw[copied..start]);
                for i in start..end {
                    out.push((donor as u8 & 127) | if i + 1 < end { 128 } else { 0 });
                    donor >>= 7;
                }
                copied = end;
            }
            None => {
                let out = output.get_or_insert_with(|| Vec::with_capacity(raw.len()));
                out.extend_from_slice(&raw[copied..frame_start]);
                copied = offset + n;
            }
        }
    }
    Ok(output.map(|mut out| {
        out.extend_from_slice(&raw[copied..]);
        out.into()
    }))
}
