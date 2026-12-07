use super::{fields, translate, Direction, Labels};
use crate::proto as pb;
use prost::Message;

const KEY: u32 = 1_000_001;
const LABEL: u32 = 3_900_000_014;

fn convert(id: u32, raw: &[u8], labels: &Labels, dir: Direction) -> Option<Vec<u8>> {
    translate::message(fields::packet(id).unwrap(), raw, labels, dir, 0).unwrap()
}

#[test]
fn split_namespaces_preserve_unrelated_mod_bytes() {
    let mut ids = Labels::default();
    ids.insert(KEY, KEY, LABEL);
    let mut raw = pb::PlayerMainDataRsp {
        player_id: KEY,
        player_label: KEY,
        channel_id: KEY,
        channel_label: KEY,
        ..Default::default()
    }
    .encode_to_vec();
    // Unknown tag 2000, non-minimal encoding of the value 1.
    let extension = [0x80, 0x7d, 0x81, 0];
    raw.extend(extension);
    let converted = convert(1006, &raw, &ids, Direction::Output).unwrap();
    assert!(converted.ends_with(&extension));
    let view = pb::PlayerMainDataRsp::decode(converted.as_slice()).unwrap();
    assert_eq!(
        (
            view.player_id,
            view.channel_id,
            view.player_label,
            view.channel_label
        ),
        (KEY, KEY, LABEL, LABEL)
    );
    for (from, to) in [(LABEL, KEY), (KEY, u32::MAX)] {
        let raw = pb::FriendSearchReq {
            search_args: from.to_string(),
        }
        .encode_to_vec();
        let result = convert(1727, &raw, &ids, Direction::Input).unwrap();
        assert_eq!(
            pb::FriendSearchReq::decode(result.as_slice())
                .unwrap()
                .search_args,
            to.to_string()
        );
    }
    let wire = pb::OtherPlayerInfoReq { player_id: KEY }.encode_to_vec();
    assert!(convert(1965, &wire, &ids, Direction::Input).is_none());
    let wrong = pb::OtherPlayerInfoReq { player_id: LABEL }.encode_to_vec();
    let invalid = convert(1965, &wrong, &ids, Direction::Input).unwrap();
    assert_eq!(
        pb::OtherPlayerInfoReq::decode(invalid.as_slice())
            .unwrap()
            .player_id,
        u32::MAX
    );
}

#[test]
fn historical_alias_rewrites_map_keys_members_and_leader_together() {
    let mut ids = Labels::default();
    ids.insert(KEY, LABEL, LABEL);
    let team = pb::MpTeamInfoRsp {
        status: 1,
        team_detail: Some(pb::MpTeamDetail {
            base: None,
            members: Some(pb::MpTeamMembers {
                leader: KEY,
                members: [(
                    KEY,
                    pb::MpPlayer {
                        player_id: KEY,
                        ..Default::default()
                    },
                )]
                .into(),
            }),
        }),
    };
    let raw = team.encode_to_vec();
    let result = convert(2423, &raw, &ids, Direction::Output).unwrap();
    let members = pb::MpTeamInfoRsp::decode(result.as_slice())
        .unwrap()
        .team_detail
        .unwrap()
        .members
        .unwrap();
    assert_eq!(members.leader, LABEL);
    assert_eq!(members.members[&LABEL].player_id, LABEL);
    let back = convert(2423, &result, &ids, Direction::Input).unwrap();
    assert_eq!(pb::MpTeamInfoRsp::decode(back.as_slice()).unwrap(), team);
}
