use anyhow::{ensure, Context};
use serde::Deserialize;
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    sync::OnceLock,
};

pub(super) type Map<K, V> = BTreeMap<K, V>;
#[derive(Default, Deserialize)]
pub(super) struct Gate {
    #[serde(default)]
    pub lv_unlock: u32,
    pub time_unlock: Option<String>,
    pub map_completion_unlock: Option<(u32, u32)>,
}
#[derive(Deserialize)]
pub(super) struct Story {
    #[serde(rename = "quest_i_d")]
    pub head: u32,
    #[serde(default)]
    pub reward: u32,
    #[serde(default)]
    pub pre_story_unlock: u32,
    #[serde(flatten)]
    pub gate: Gate,
    #[serde(skip)]
    pub chapter: u32,
}
#[derive(Deserialize)]
pub(super) struct Chapter {
    #[serde(default)]
    pub pre_chapter_unlock: u32,
    pub story_list: Vec<u32>,
    #[serde(flatten)]
    pub gate: Gate,
}
#[derive(Deserialize)]
pub(super) struct Extra {
    pub quest_i_d: u32,
    #[serde(default)]
    pub quest_unlock: u32,
    #[serde(flatten)]
    pub gate: Gate,
}
#[derive(Deserialize)]
pub(super) struct Step {
    #[serde(default)]
    pub new_type: u32,
    #[serde(default)]
    pub quest_group: u32,
    #[serde(default)]
    pub reward: u32,
    #[serde(default)]
    pub limit_num: u32,
    #[serde(default)]
    pub is_immed_reward: bool,
    #[serde(default)]
    condition_set_group_i_d: u32,
    #[serde(skip)]
    pub phases: Vec<Vec<u32>>,
    #[serde(skip)]
    pub has_conditions_table: bool,
}
#[derive(Deserialize)]
pub(super) struct Objective {
    #[serde(default)]
    pub new_achieve_condition: u32,
    #[serde(default = "one")]
    pub count_param: u32,
    #[serde(default)]
    pub param: Vec<Value>,
}
fn one() -> u32 {
    1
}
#[derive(Deserialize)]
pub(super) struct Commission {
    pub quest_i_d: u32,
    #[serde(default)]
    pub limit_level: u32,
    #[serde(default)]
    pub before_i_d: Vec<u32>,
    #[serde(skip)]
    pub actor: u32,
}
pub(super) struct Config {
    pub stories: Map<u32, Story>,
    pub chapters: Map<u32, Chapter>,
    pub steps: Map<u32, Step>,
    pub groups: Map<u32, Vec<u32>>,
    pub objectives: Map<u32, Objective>,
    pub scene_points: Map<u32, u64>,
    pub extra: Map<u32, Extra>,
    pub extra_ends: BTreeSet<u32>,
    pub commissions: Map<u32, Commission>,
    pub event_quests: BTreeSet<u32>,
    pub mechanisms: Map<u32, Vec<u32>>,
    pub mechanism_ranges: Map<(u32, u32), f64>,
    pub entries: Map<u32, Vec<u32>>,
    pub by_condition: Map<u32, Vec<u32>>,
    pub special_dialogues: BTreeSet<u32>,
    pub dialogue_aliases: BTreeSet<u32>,
    pub areas: BTreeSet<(u32, u32)>,
    pub map_markers: BTreeSet<(u32, u32, u32)>,
    pub map_caps: Map<(u32, u32), u32>,
    pub facts: Map<(u32, Option<u32>), Vec<u32>>,
    pub prior: Map<u32, Prior>,
}
pub(super) enum Prior {
    Dungeon(u32),
    Field(u32, &'static str, u32),
}
static DIRECTORY: OnceLock<Config> = OnceLock::new();
pub(super) fn cfg() -> &'static Config {
    DIRECTORY.get().expect("story directory loaded at startup")
}
fn table<'a>(data: &'a Value, name: &str) -> anyhow::Result<&'a Vec<Value>> {
    data[name]["datas"]
        .as_array()
        .with_context(|| format!("missing resource table {name}"))
}
fn id(row: &Value) -> anyhow::Result<u32> {
    Ok(row["i_d"].as_u64().context("missing resource ID")? as u32)
}
fn indexed<T: serde::de::DeserializeOwned>(data: &Value, key: &str) -> anyhow::Result<Map<u32, T>> {
    table(data, key)?
        .iter()
        .filter(|r| r.get("i_d").is_some())
        .map(|r| {
            Ok((
                id(r)?,
                serde_json::from_value(r.clone())
                    .with_context(|| format!("invalid {key} row {}", r["i_d"]))?,
            ))
        })
        .collect()
}
pub(crate) fn load(root: &Path) -> anyhow::Result<()> {
    if DIRECTORY.get().is_some() {
        return Ok(());
    }
    let read = |name: &str| -> anyhow::Result<Value> {
        Ok(serde_json::from_slice(&std::fs::read(
            root.join("data").join(format!("{name}.json")),
        )?)?)
    };
    let story = read("Story")?;
    let quest = read("Quest")?;
    let mut stories = indexed::<Story>(&story, "story")?;
    let chapters = indexed::<Chapter>(&story, "story_chapter")?;
    let mut groups = Map::<u32, Vec<u32>>::new();
    let mut steps = indexed::<Step>(&quest, "quest")?;
    let objectives = indexed::<Objective>(&read("Achieve")?, "achieve")?;
    let mut phases = Map::new();
    for r in table(&quest, "condition_set_group")? {
        let list: Vec<Vec<u32>> = r["quest_condition_set"]
            .as_array()
            .into_iter()
            .flatten()
            .map(|p| serde_json::from_value(p["achieve_condition_i_d"].clone()).unwrap_or_default())
            .collect();
        phases.insert(id(r)?, list);
    }
    let mut by_condition = Map::<u32, Vec<u32>>::new();
    for r in table(&quest, "quest")? {
        let qid = id(r)?;
        let step = steps.get_mut(&qid).unwrap();
        groups.entry(step.quest_group).or_default().push(qid);
        if let Some(group) = phases.get(&step.condition_set_group_i_d) {
            step.has_conditions_table = true;
            step.phases = group.clone();
        }
        for c in step.phases.iter().flatten() {
            by_condition.entry(*c).or_default().push(qid);
        }
    }
    for (cid, ch) in &chapters {
        for sid in &ch.story_list {
            let s = stories.get_mut(sid).context("missing chapter story")?;
            ensure!(
                s.chapter == 0 && groups.get(&s.head).and_then(|g| g.first()) == Some(&s.head),
                "invalid chapter chain {sid}"
            );
            s.chapter = *cid;
        }
    }
    stories.retain(|_, s| s.chapter != 0);
    let mut extra = Map::new();
    let mut extra_ends = BTreeSet::new();
    for row in table(&story, "extra_chapter")? {
        for e in row["extra_quest"].as_array().into_iter().flatten() {
            let rule: Extra = serde_json::from_value(e.clone())?;
            let last = groups
                .get(&rule.quest_i_d)
                .and_then(|g| g.last())
                .context("missing extra story")?;
            let step = &steps[last];
            if step.reward != 0 && !step.is_immed_reward && step.limit_num == 1 {
                extra_ends.insert(*last);
            }
            extra.insert(rule.quest_i_d, rule);
        }
    }
    let npc = read("NPC")?;
    let pools = indexed::<Value>(&npc, "delegate_quest_pool")?;
    let mut commissions = Map::new();
    for r in table(&npc, "info")? {
        for offer in r["funcs"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|f| f["new_n_p_c_function"] == 13)
        {
            let pool = &pools[&(offer["sub_meter_i_d"].as_u64().context("delegate pool")? as u32)];
            for row in pool["delegate_quest_pool_group_info"]
                .as_array()
                .into_iter()
                .flatten()
            {
                let mut c: Commission = serde_json::from_value(row.clone())?;
                c.actor = id(r)?;
                commissions.insert(c.quest_i_d, c);
            }
        }
    }
    let mut scene_points = Map::new();
    let mut map_caps = Map::new();
    for r in table(&read("Scene")?, "scene_progress")? {
        scene_points.insert(
            id(r)?,
            r["scene_progress_info"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|r| r["total"].as_u64())
                .sum(),
        );
        for cap in r["scene_progress_info"].as_array().into_iter().flatten() {
            map_caps.insert(
                (
                    id(r)?,
                    cap["new_progress_type"].as_u64().unwrap_or(0) as u32,
                ),
                cap["total"].as_u64().unwrap_or(0) as u32,
            );
        }
    }
    let marker_data: Map<u32, Map<u32, Vec<u32>>> =
        serde_json::from_value(read("StoryMapPoints")?)?;
    let mut map_markers = BTreeSet::new();
    for (scene, groups) in marker_data {
        for (kind, ids) in groups {
            for point in ids {
                map_markers.insert((scene, kind, point));
            }
        }
    }
    // A resource group is not necessarily the mechanism sent over the wire.
    // For example group 1000431 contains the rewind mechanism 1000451.
    let mut mechanism_ranges = Map::new();
    for group in table(&quest, "quest_resource")? {
        for item in group["quest_resource_items"]
            .as_array()
            .into_iter()
            .flatten()
        {
            if item["new_quest_resource_type"] != 2 {
                continue;
            }
            if let (Some(scene), Some(trigger), Some(show)) = (
                item["scene_i_d"].as_u64(),
                item["quest_resource_i_d"].as_u64(),
                item["track_show"].as_f64(),
            ) {
                mechanism_ranges.insert((scene as u32, trigger as u32), show.clamp(0., 6.5));
            }
        }
    }
    let mut mechanisms = Map::<u32, Vec<u32>>::new();
    let mut entries = Map::<u32, Vec<u32>>::new();
    let mut facts = Map::<(u32, Option<u32>), Vec<u32>>::new();
    for (id, goal) in &objectives {
        if by_condition.contains_key(id) && goal.param.len() <= 1 {
            let num = goal
                .param
                .first()
                .and_then(Value::as_u64)
                .and_then(|n| u32::try_from(n).ok());
            if goal.param.is_empty() || num.is_some() {
                facts
                    .entry((goal.new_achieve_condition, num))
                    .or_default()
                    .push(*id);
            }
        }
        if let Some(target) = goal.param.first().and_then(Value::as_u64) {
            match goal.new_achieve_condition {
                39 if goal.param.len() == 1 => entries.entry(target as u32).or_default().push(*id),
                40 => mechanisms.entry(target as u32).or_default().push(*id),
                _ => {}
            }
        }
    }
    let mut special_dialogues = BTreeSet::new();
    let mut dialogue_aliases = BTreeSet::from([10006]);
    for sid in [1000606, 1000608, 1000705] {
        for step in &groups[&stories[&sid].head] {
            for c in steps[step].phases.iter().flatten() {
                special_dialogues.insert(*c);
                if let Some(alias) = objectives[c].param.get(1).and_then(Value::as_u64) {
                    dialogue_aliases.insert(alias as u32);
                }
            }
        }
    }
    let event_quests = table(&read("Activity")?, "activity")?
        .iter()
        .filter_map(|r| r["quest_i_d"].as_u64().map(|k| k as u32))
        .collect();
    let mut areas = BTreeSet::new();
    for r in table(&read("Area")?, "area_data")? {
        for device in r["area_data_group"].as_array().into_iter().flatten() {
            if let Some(n) = device["area_i_d"].as_u64() {
                areas.insert((id(r)?, n as u32));
            }
        }
    }
    let mut special = Map::new();
    for row in table(&read("Flag")?, "flag")? {
        let scene = row["scene_i_d"].as_u64().unwrap_or_default() as u32;
        for group in row["flag_group_info"].as_array().into_iter().flatten() {
            if group["index"] == 1
                && group["is_item_unlock"] == true
                && matches!(group["new_mission_type"].as_u64(), Some(2 | 6))
            {
                if let Some(target) = group["relation_i_d"].as_u64() {
                    special.insert(target as u32, scene);
                }
            }
        }
    }
    let mut prior = Map::new();
    for (&id, goal) in &objectives {
        if !by_condition.contains_key(&id) || goal.count_param != 1 || goal.param.len() != 1 {
            continue;
        }
        let Some(target) = goal.param[0].as_u64().map(|n| n as u32) else {
            continue;
        };
        let fact = match (goal.new_achieve_condition, id) {
            (6, _) => Prior::Dungeon(target),
            (_, 11000531 | 11000641) => Prior::Field(1, "flag_wins", target),
            (_, 11000741) => Prior::Field(1, "scenic_spots", target),
            (4, _) if special.contains_key(&target) => {
                Prior::Field(special[&target], "flag_wins", target)
            }
            _ => continue,
        };
        prior.insert(id, fact);
    }
    DIRECTORY
        .set(Config {
            stories,
            chapters,
            groups,
            steps,
            objectives,
            scene_points,
            extra,
            extra_ends,
            commissions,
            event_quests,
            mechanisms,
            mechanism_ranges,
            entries,
            by_condition,
            special_dialogues,
            dialogue_aliases,
            areas,
            map_markers,
            map_caps,
            facts,
            prior,
        })
        .map_err(|_| anyhow::anyhow!("concurrent story initialization"))
}
