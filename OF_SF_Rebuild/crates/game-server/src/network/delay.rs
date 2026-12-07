use std::sync::{
    atomic::{AtomicU64, Ordering::Relaxed},
    mpsc::{self, SyncSender},
    OnceLock,
};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub(super) static SESSION_GATE: Stage = Stage::new("session_gate");
pub(super) static DISPATCH: Stage = Stage::new("dispatch");
pub(super) static WRITE: Stage = Stage::new("socket_write");
pub(super) static PONG_QUEUE: Stage = Stage::new("pong_queue");

struct Sample {
    utc_ms: u64,
    stage: &'static str,
    message_id: u32,
    elapsed: Duration,
}

static REPORTS: OnceLock<Option<SyncSender<Sample>>> = OnceLock::new();

pub(super) fn start() {
    REPORTS.get_or_init(|| {
        let (tx, rx) = mpsc::sync_channel::<Sample>(32);
        std::thread::Builder::new()
            .name("game-latency-log".into())
            .spawn(move || {
                while let Ok(sample) = rx.recv() {
                    eprintln!(
                        "game_latency utc_ms={} stage={} message_id={} elapsed_ms={}",
                        sample.utc_ms,
                        sample.stage,
                        sample.message_id,
                        sample.elapsed.as_millis()
                    );
                }
            })
            .ok()
            .map(|_| tx)
    });
}

pub(super) struct Stage {
    name: &'static str,
    next_sample_ms: AtomicU64,
}

impl Stage {
    const fn new(name: &'static str) -> Self {
        Self {
            name,
            next_sample_ms: AtomicU64::new(0),
        }
    }

    pub(super) fn record(&self, message_id: u32, elapsed: Duration) {
        if elapsed < Duration::from_secs(1) {
            return;
        }
        let utc_ms = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis() as u64;
        let next = self.next_sample_ms.load(Relaxed);
        if let Some(Some(queue)) = REPORTS.get() {
            if utc_ms >= next
                && self
                    .next_sample_ms
                    .compare_exchange(next, utc_ms + 2_000, Relaxed, Relaxed)
                    .is_ok()
            {
                // Diagnostics must never hold a session up while the log volume is busy.
                let _ = queue.try_send(Sample {
                    utc_ms,
                    stage: self.name,
                    message_id,
                    elapsed,
                });
            }
        }
    }
}
