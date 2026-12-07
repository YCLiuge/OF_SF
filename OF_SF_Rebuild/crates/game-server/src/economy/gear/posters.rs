use super::*;
use crate::economy::{catalog,settle};

pub(super) async fn claim(tx:&mut Tx<'_>,uid:i64,q:pb::PosterIllustrationRewardReq)->Result<ResultFrame,sqlx::Error>{
    let id=q.poster_illustration_id;
    let fail=|c|ResultFrame::new(c,pb::PosterIllustrationRewardRsp::default());
    let Some(templates)=equipment::get()?.illustrations.get(&id) else{return Ok(fail(12))};
    let claimed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM of_native_goal_claims WHERE uid=$1 AND system='poster_illustration' AND key=$2)")
        .bind(uid).bind(i64::from(id)).fetch_one(&mut **tx).await?;
    if claimed{return Ok(fail(382))}
    let owned=settle::owned(tx,uid).await?;
    let Some(template)=templates.iter().rev().find(|t|owned.contains(t)) else{return Ok(fail(381))};
    let amount=match catalog::get()?.items.get(template).map(|t|t.quality){Some(3)=>15,Some(4)=>20,_=>return Ok(fail(12))};
    let mut trade=settle::Trade::load(tx,uid,&[102]).await?;
    let gain=match trade.change(102,amount){Ok(item)=>item,Err(code)=>return Ok(fail(code))};
    sqlx::query("INSERT INTO of_native_goal_claims VALUES($1,'poster_illustration',$2)").bind(uid).bind(i64::from(id)).execute(&mut **tx).await?;
    let mut result=ResultFrame::new(1,pb::PosterIllustrationRewardRsp{items:vec![gain],poster_illustration:Some(pb::PosterIllustration{
        poster_illustration_id:id,status:pb::RewardStatus::Reward as i32}),..Default::default()});
    result.pack=Some(trade.save(tx,uid).await?);
    result.events.push(161);
    Ok(result)
}
pub(super) async fn upgrade(tx:&mut Tx<'_>,uid:i64,fresh:bool,q:pb::PosterStarUpReq)->Result<ResultFrame,sqlx::Error>{
    let fail=|code|ResultFrame::new(code,pb::PosterStarUpRsp::default());
    let key=q.poster_instance_id;
    let consume:BTreeSet<u32>=q.cost_poster_instance_id.iter().copied().collect();
    let mut keys=consume.clone();keys.insert(key);
    let mut bag=items(tx,uid,true,&keys).await?;
    let Some(mut target)=bag.remove(&key) else{return Ok(fail(3))};
    let Some(Item::Poster(poster))=target.main_item.as_mut().and_then(|m|m.item.as_mut()) else{return Ok(fail(3))};
    let Some(stars)=equipment::get()?.poster_stars.get(&poster.poster_id).filter(|s|s.contains(&poster.star)) else{return Ok(fail(12))};
    let max=*stars.last().expect("nonempty star table");
    if poster.star==max{return Ok(fail(380))}
    if consume.is_empty() || consume.contains(&key) || consume.len()!=q.cost_poster_instance_id.len(){return Ok(fail(3))}
    let actors=roster(tx,uid,fresh).await?;
    let assigned:BTreeSet<_>=actors.values().flat_map(|c|&c.equipment_presets).flat_map(|p|&p.posters).map(|s|s.poster_id).collect();
    let mut total=poster.star;
    for id in &consume{
        let Some((Item::Poster(material),_,_))=bag.get(id).and_then(kind) else{return Ok(fail(3))};
        if material.poster_id!=poster.poster_id || material.wearer_id!=0 || assigned.contains(id) || !stars.contains(&material.star){return Ok(fail(3))}
        total=total.saturating_add(material.star).min(max);
    }
    poster.star=total;
    let character=actors.into_values().filter(|c|c.character_id==poster.wearer_id ||
        c.equipment_presets.iter().flat_map(|p|&p.posters).any(|s|s.poster_id==key)).collect();
    let ids:Vec<_>=consume.into_iter().map(i64::from).collect();
    sqlx::query("WITH removed AS (DELETE FROM of_native_econ_items WHERE uid=$1 AND instance AND item_key=ANY($2))
        INSERT INTO of_native_econ_removed(uid,instance,item_key) SELECT $1,true,unnest($2::bigint[]) ON CONFLICT DO NOTHING")
        .bind(uid).bind(ids).execute(&mut **tx).await?;
    save_item(tx,uid,key,true,&target).await?;
    let mut result=ResultFrame::new(1,pb::PosterStarUpRsp{poster_instance_id:key,cost_poster_instance_id:q.cost_poster_instance_id,
        star:total,character,..Default::default()});
    result.change=Change::Instances([key].into());
    result.pack=Some(pb::PackNotice{status:1,items:vec![target],..Default::default()});
    result.events.push(160);
    Ok(result)
}
