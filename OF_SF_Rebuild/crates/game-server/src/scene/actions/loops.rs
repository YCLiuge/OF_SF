//! Limit repeated starts, never the movement stream or an action transition.
//! State belongs to a room member, so it cannot follow a connection to another room.
use std::time::{Duration, Instant};

const REPLAY_INTERVAL: Duration = Duration::from_millis(200);

// Two adjacent taps are legitimate. After that allow one identical replay per
// interval. Rejected requests never push the deadline forward or queue a timer.
struct Run<T> {
    event: T,
    next: Instant,
}

fn limited<T: Eq>(run: &Option<Run<T>>, event: &T, now: Instant) -> bool {
    run.as_ref()
        .is_some_and(|r| r.event == *event && now < r.next)
}

fn published<T: Eq>(run: &mut Option<Run<T>>, event: T, now: Instant) {
    let next = match run {
        Some(r) if r.event == event => (r.next + REPLAY_INTERVAL).max(now),
        _ => now,
    };
    *run = Some(Run { event, next });
}

#[derive(Default)]
pub(super) struct Playback {
    solo: Option<Run<u32>>,
    shot: Option<Run<[u8; 32]>>,
}

impl Playback {
    pub(super) fn repeating(&self, action: u32, now: Instant) -> bool {
        limited(&self.solo, &action, now)
    }

    pub(super) fn started(&mut self, action: u32, now: Instant) {
        if self.solo.as_ref().is_none_or(|r| r.event != action) {
            self.shot = None;
        }
        published(&mut self.solo, action, now);
    }

    pub(super) fn instant(&mut self, digest: [u8; 32], now: Instant) -> bool {
        if limited(&self.shot, &digest, now) {
            return false;
        }
        published(&mut self.shot, digest, now);
        true
    }

    pub(super) fn pose_changed(&mut self) {
        self.shot = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_continuous_identical_run_is_paced() {
        let mut state = Playback::default();
        let at = Instant::now();
        for _ in 0..2 {
            assert!(!state.repeating(3385, at));
            state.started(3385, at);
            assert!(state.instant([1; 32], at));
        }
        for ms in 1..200 {
            let now = at + Duration::from_millis(ms);
            assert!(state.repeating(3385, now));
            assert!(!state.instant([1; 32], now));
        }
        assert!(!state.repeating(3385, at + REPLAY_INTERVAL));
        assert!(state.instant([1; 32], at + REPLAY_INTERVAL));
        assert!(state.instant([2; 32], at + REPLAY_INTERVAL));
        assert!(!state.repeating(3386, at));
        state.started(3386, at);
        assert!(!state.repeating(3385, at));
        for i in 1..100 {
            let now = at + Duration::from_millis(i * 900);
            assert!(!state.repeating(3385, now));
            state.started(3385, now);
        }
    }
}
