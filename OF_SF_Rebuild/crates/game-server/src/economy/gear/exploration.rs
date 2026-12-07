use super::*;
pub(crate) struct Worn {
    pub items: Vec<pb::ItemDetail>,
    view: pb::SceneCharacter,
}
pub(crate) async fn wear_exploration(
    tx: &mut Tx<'_>,
    uid: i64,
    cid: u32,
    key: u32,
) -> Result<Option<Worn>, sqlx::Error> {
    let fresh: bool =
        sqlx::query_scalar("SELECT main_snapshot IS NULL FROM of_native_players WHERE uid=$1")
            .bind(uid)
            .fetch_one(&mut **tx)
            .await?;
    let Some(mut actor) = roster(tx, uid, fresh).await?.remove(&cid) else {
        return Ok(None);
    };
    let Some(preset) = actor
        .equipment_presets
        .iter_mut()
        .find(|x| x.preset_index == actor.in_use_equipment_preset_index)
    else {
        return Ok(None);
    };
    let Some(mut item) = items(tx, uid, true, &[key].into()).await?.remove(&key) else {
        return Ok(None);
    };
    let Some(info) = item.main_item.as_mut() else {
        return Ok(None);
    };
    let rule = equipment::get()?;
    let (slot, wearer, tag) = match info.item.as_mut() {
        Some(Item::Weapon(w)) if rule.compatible(cid, 2, info.item_id, 0) => {
            (&mut preset.weapon, &mut w.wearer_id, 2)
        }
        Some(Item::Armor(a)) => {
            let Some(part) = preset
                .armors
                .iter_mut()
                .find(|p| rule.compatible(cid, 3, info.item_id, p.equip_type))
            else {
                return Ok(None);
            };
            (&mut part.armor_id, &mut a.wearer_id, 3)
        }
        _ => return Ok(None),
    };
    let previous = *slot;
    let mut changed = vec![];
    if previous != 0 {
        let Some(mut old) = items(tx, uid, true, &[previous].into())
            .await?
            .remove(&previous)
        else {
            return Ok(None);
        };
        match old.main_item.as_mut().and_then(|m| m.item.as_mut()) {
            Some(Item::Weapon(w)) if tag == 2 => w.wearer_id = 0,
            Some(Item::Armor(a)) if tag == 3 => a.wearer_id = 0,
            _ => return Ok(None),
        }
        save_item(tx, uid, previous, true, &old).await?;
        changed.push(old);
    }
    *slot = key;
    *wearer = cid;
    save_item(tx, uid, key, true, &item).await?;
    changed.push(item);
    save_actor(tx, uid, &actor).await?;
    let Some(view) = projection::build(tx, uid, fresh, &Change::Actors([cid].into()))
        .await?
        .remove(&cid)
    else {
        return Ok(None);
    };
    Ok(Some(Worn {
        items: changed,
        view,
    }))
}
impl Worn {
    pub fn publish(&self, scene: &Scene, p: &Peer) -> std::io::Result<()> {
        scene.update_equipment_view(p, pb::SceneActionType::UpdateEquip as i32, true, |view| {
            let Some(team) = view.team.as_mut() else {
                return false;
            };
            let mut changed = false;
            for c in [&mut team.char1, &mut team.char2, &mut team.char3]
                .into_iter()
                .flatten()
            {
                if c.char_id == self.view.char_id {
                    changed |= projection::apply(c, &self.view)
                }
            }
            changed
        })
    }
}
