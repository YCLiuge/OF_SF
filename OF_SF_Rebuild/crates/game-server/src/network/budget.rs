use std::sync::Arc;
use tokio::sync::{OwnedSemaphorePermit, Semaphore};

/// Receivers normally charge separate counters. Large frames can borrow idle
/// capacity anywhere in the realm, including scattered free bytes.
pub(super) struct OutputBudget {
    lanes: Box<[Arc<Semaphore>]>,
}

pub(super) enum Charge {
    Single { _permit: OwnedSemaphorePermit },
    Split { _permits: Vec<OwnedSemaphorePermit> },
}

impl Charge {
    pub fn one(permit: OwnedSemaphorePermit) -> Self { Self::Single { _permit: permit } }
}

impl OutputBudget {
    pub fn new(bytes: usize) -> Self {
        let lanes = (bytes / (super::wire::MAX_BODY + 32)).clamp(1,32);
        Self::striped(bytes, lanes)
    }
    fn striped(bytes: usize, count: usize) -> Self {
        let lanes = (0..count).map(|i| Arc::new(Semaphore::new(bytes/count + usize::from(i<bytes%count)))).collect();
        Self { lanes }
    }
    pub fn available_permits(&self) -> usize {
        self.lanes.iter().map(|s|s.available_permits()).sum()
    }
    pub fn charge(&self, uid: u32, mut bytes: u32) -> Option<Charge> {
        let first=uid as usize % self.lanes.len();
        let lanes=||self.lanes[first..].iter().chain(&self.lanes[..first]);
        for lane in lanes() {
            if let Ok(permit)=lane.clone().try_acquire_many_owned(bytes) {
                return Some(Charge::one(permit))
            }
        }
        let mut permits=Vec::new();
        for lane in lanes() {
            let n=bytes.min(lane.available_permits() as u32);
            if n==0 {continue}
            if let Ok(permit)=lane.clone().try_acquire_many_owned(n) {
                bytes-=n;
                permits.push(permit);
                if bytes==0 {return Some(Charge::Split{_permits:permits})}
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fragmented_capacity_lends_and_refunds_the_whole_charge() {
        let budget=OutputBudget::striped(2048,4);
        let occupants:Vec<_>=(0..4).map(|uid|budget.charge(uid,300).unwrap()).collect();
        assert_eq!(budget.available_permits(),848);
        assert!(budget.charge(3,849).is_none());
        let across=budget.charge(3,848).unwrap();
        assert_eq!(budget.available_permits(),0);
        drop(occupants);
        assert_eq!(budget.available_permits(),1200);
        drop(across);
        assert_eq!(budget.available_permits(),2048);
    }
}
