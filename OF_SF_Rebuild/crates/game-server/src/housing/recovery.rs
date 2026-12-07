use super::furniture::{adjust, occupied};
use super::*;
impl Housing {
    pub(super) async fn recover(db: &PgPool) -> Result<()> {
        let roles:Vec<i64>=sqlx::query_scalar("SELECT player FROM of_native_home_hand UNION SELECT player FROM of_native_home_furniture f WHERE NOT EXISTS(SELECT FROM of_native_players p WHERE p.uid=f.room)").fetch_all(db).await?;
        for uid in roles {
            let mut tx = db.begin().await?;
            Self::release(&mut tx, uid, None).await?;
            tx.commit().await?;
        }
        sqlx::query("DELETE FROM of_native_home_receipts")
            .execute(db)
            .await?;
        Ok(())
    }
    async fn release(
        tx: &mut Tx<'_>,
        uid: i64,
        room: Option<u32>,
    ) -> Result<(
        Vec<pb::ItemDetail>,
        Vec<(u32, pb::SceneGardenFurnitureRemoveNotice)>,
    )> {
        let held: Option<i64> =
            sqlx::query_scalar("DELETE FROM of_native_home_hand WHERE player=$1 RETURNING item")
                .bind(uid)
                .fetch_optional(&mut **tx)
                .await?;
        let rows:Vec<(i64,i64,i64)>=sqlx::query_as("DELETE FROM of_native_home_furniture f WHERE player=$1 AND ($2::bigint IS NULL OR room=$2) AND NOT EXISTS(SELECT FROM of_native_players p WHERE p.uid=f.room) RETURNING room,fid,item").bind(uid).bind(room.map(i64::from)).fetch_all(&mut **tx).await?;
        let mut back = std::collections::BTreeMap::<u32, i64>::new();
        if let Some(item) = held {
            *back.entry(item as u32).or_default() += 1
        }
        let mut removals = Vec::new();
        for (ch, fid, item) in rows {
            *back.entry(item as u32).or_default() += 1;
            removals.push((
                ch as u32,
                pb::SceneGardenFurnitureRemoveNotice {
                    status: 1,
                    furniture_id: fid,
                    item_id: item as u32,
                    ..Default::default()
                },
            ));
        }
        let mut bag = Vec::new();
        let reserved = occupied(tx, uid).await?;
        for (item, amount) in back {
            let mut d = adjust(tx, uid, item, amount)
                .await?
                .context("reserved furniture has no refundable stack")?;
            if let Some(pb::item_info::Item::BaseItem(b)) =
                d.main_item.as_mut().and_then(|m| m.item.as_mut())
            {
                b.num += reserved.get(&item).copied().unwrap_or(0);
            }
            bag.push(d)
        }
        Ok((bag, removals))
    }
    pub async fn leave(
        &self,
        db: &PgPool,
        s: &Scene,
        p: &Peer,
        old: Key,
        disconnect: bool,
    ) -> Result<()> {
        if !self.activity.lock().unwrap().contains(&p.player.uid) {
            return Ok(());
        }
        let _gate = self.gate(old.1).await;
        let uid = i64::from(p.player.uid);
        let mut tx = db.begin().await?;
        Self::db_gate(&mut tx, old.1).await?;
        sqlx::query_scalar::<_, i64>(
            "SELECT uid FROM of_native_players WHERE uid=$1 FOR NO KEY UPDATE",
        )
        .bind(uid)
        .fetch_one(&mut *tx)
        .await?;
        let (items, removes) = Self::release(&mut tx, uid, Some(old.1)).await?;
        if disconnect {
            sqlx::query("DELETE FROM of_native_home_receipts WHERE player=$1 AND epoch=$2")
                .bind(uid)
                .bind(p.player.epoch)
                .execute(&mut *tx)
                .await?;
        }
        let active = Self::public_active(&mut tx, old).await?;
        tx.commit().await?;
        self.mark_room(old, active);
        if !active && !private(old.1) {
            s.clear_house(old)
        }
        self.activity.lock().unwrap().remove(&p.player.uid);
        for (ch, msg) in removes {
            if msg.item_id == 5044010 {
                s.remove_board((PLAZA, ch), msg.furniture_id)
            }
            s.vacate_chairs(
                (PLAZA, ch),
                &self.seats.handles(msg.furniture_id, msg.item_id),
            );
            s.publish_room((PLAZA, ch), 1698, msg.encode_to_vec().into(), None)
        }
        if !disconnect && !items.is_empty() {
            send(
                p,
                1400,
                0,
                pb::PackNotice {
                    status: 1,
                    items,
                    ..Default::default()
                },
            )?
        }
        Ok(())
    }
}
pub async fn reserved(pool: &PgPool, uid: i64) -> Result<HashMap<u32, i64>> {
    let mut tx = pool.begin().await?;
    let rows = occupied(&mut tx, uid).await?;
    tx.commit().await?;
    Ok(rows)
}
pub fn add_reserved(items: &mut [pb::ItemDetail], counts: &HashMap<u32, i64>) {
    for detail in items {
        if let Some(m) = &mut detail.main_item {
            if let Some(n) = counts.get(&m.item_id) {
                if let Some(pb::item_info::Item::BaseItem(b)) = &mut m.item {
                    b.num += n;
                }
            }
        }
    }
}
