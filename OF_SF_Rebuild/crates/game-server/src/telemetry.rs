use crate::message_ids;
use std::sync::atomic::{AtomicU64,Ordering::Relaxed};

#[repr(align(64))]
#[derive(Default)]
struct Counter(AtomicU64);

pub struct Telemetry{
    requests:[Counter;64],
    missing:Box<[AtomicU64]>,
    plaza:[PlazaCounters;64],
}
const PLAZA_IDS:[u32;12]=[1911,1913,1919,1923,1951,1967,1977,1999,2003,2209,2671,2673];
#[repr(align(64))]
struct PlazaCounters([AtomicU64;12]);
impl Telemetry{
    pub fn new()->Self{
        Self{requests:std::array::from_fn(|_|Counter::default()),missing:(0..=4702).map(|_|AtomicU64::new(0)).collect(),plaza:std::array::from_fn(|_|PlazaCounters(std::array::from_fn(|_|AtomicU64::new(0))))}
    }
    pub fn received(&self,uid:u32){self.requests[uid as usize%self.requests.len()].0.fetch_add(1,Relaxed);}
    pub fn missing(&self,id:u32){if let Some(value)=self.missing.get(id as usize){value.fetch_add(1,Relaxed);}}
    pub fn requests(&self)->u64{self.requests.iter().map(|c|c.0.load(Relaxed)).sum()}
    pub fn total_missing(&self)->u64{self.missing.iter().map(|v|v.load(Relaxed)).sum()}
    pub fn plaza_received(&self,uid:u32,id:u32){if let Ok(slot)=PLAZA_IDS.binary_search(&id){self.plaza[uid as usize%64].0[slot].fetch_add(1,Relaxed);}}
    pub fn plaza_activity(&self)->Vec<serde_json::Value>{PLAZA_IDS.iter().enumerate().map(|(i,&id)|serde_json::json!({"id":id,"request":message_ids::legacy_response(id).map(|p|p.1),"requests":self.plaza.iter().map(|s|s.0[i].load(Relaxed)).sum::<u64>()})).collect()}
    pub fn busiest_missing(&self)->Vec<serde_json::Value>{
        let mut counts:Vec<_>=self.missing.iter().enumerate().filter_map(|(i,n)|{
            let count=n.load(Relaxed);(count!=0).then_some((count,i as u32))
        }).collect();
        counts.sort_unstable_by(|a,b|b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
        counts.into_iter().take(16).filter_map(|(count,id)|message_ids::legacy_response(id)
            .map(|(_,name)|serde_json::json!({"id":id,"name":name,"count":count}))).collect()
    }
}
