//! Loopback administration with independent SQL capacity, operation-level access and audit.
mod actions;
pub(crate) mod calendar;
mod codes;
mod configuration;
pub(crate) mod fireworks;
pub(crate) mod resources;
pub(crate) use codes::redeem;
mod mail;
pub(crate) use mail::{load_mail_batches, poll_mail, CampaignMail, MailPoll};
mod directory;
mod game;
mod identity;
pub(crate) mod import;
mod notices;
mod offline;
pub(crate) mod profile_issue;
pub(crate) use offline::offline_command;
mod panel;
pub(crate) mod photos;
mod protocol;
mod releases;
mod reports;
pub(crate) mod rules;
pub(crate) use releases::download;
pub(crate) use reports::game_operation;
mod status;
pub(crate) use status::update_notice;
pub(crate) mod moonspots;
use crate::runtime::Runtime;
use anyhow::{ensure, Context, Result};
pub use game::gm_command;
pub(crate) use notices::public_http;
pub(crate) use notices::public_feed;
use sha2::{Digest, Sha256};
use std::{env, sync::Arc, time::Duration};
use tokio::{
    net::TcpListener,
    sync::{watch, Semaphore},
    task::JoinSet,
};

const VERSION: &str = "overfield.admin/v1";
const CORE: &[(&str, &str)] = &[
    ("realm.status", "Read lifecycle and durable player counts."),
    (
        "realm.telemetry",
        "Read native runtime, persistence, network and SQL metrics.",
    ),
    ("capacity.get", "Read live TCP admissions and capacity."),
    ("accounts.list", "Page the registered player directory."),
    ("realm.online", "Page in-world players."),
];
fn operations() -> impl Iterator<Item = (&'static str, &'static str)> {
    CORE.iter()
        .chain(actions::READS)
        .chain(actions::WRITES)
        .chain(configuration::READS)
        .chain(configuration::WRITES)
        .chain(offline::OPERATIONS)
        .copied()
}
fn is_write(name: &str) -> bool {
    if offline::contains(name) {
        return true;
    }
    actions::WRITES
        .iter()
        .chain(configuration::WRITES)
        .any(|(n, _)| *n == name)
}
pub(crate) fn operation_names() -> Vec<&'static str> {
    operations().map(|(name, _)| name).collect()
}
struct Page {
    query: String,
    offset: i64,
    limit: i64,
}
#[derive(Debug)]
struct Fault(u16, &'static str);
impl Fault {
    fn bad() -> Self {
        Self(400, "invalid_request")
    }
    fn unknown() -> Self {
        Self(404, "unknown_operation")
    }
}
impl From<sqlx::Error> for Fault {
    fn from(_: sqlx::Error) -> Self {
        Self(503, "storage_error")
    }
}

pub async fn migrate(db: &sqlx::PgPool) -> Result<(), sqlx::Error> {
    sqlx::raw_sql(include_str!("management/policy.sql"))
        .execute(db)
        .await?;
    Ok(())
}

pub(crate) struct ManagerListener {
    listener: TcpListener,
    service: Arc<protocol::Service>,
}

pub(crate) async fn prepare(
    rt: Arc<Runtime>,
    admission: Arc<rebuild_gateway::Admission>,
    shutdown: Arc<tokio::sync::Notify>,
) -> Result<Option<ManagerListener>> {
    let port: u16 = env::var("OF_ADMIN_PORT")
        .unwrap_or_else(|_| "0".into())
        .parse()
        .context("invalid OF_ADMIN_PORT")?;
    if port == 0 {
        return Ok(None);
    }
    let token = env::var("OF_ADMIN_TOKEN").context("OF_ADMIN_PORT requires OF_ADMIN_TOKEN")?;
    ensure!(
        (32..=256).contains(&token.len())
            && token
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"-._~".contains(&b)),
        "OF_ADMIN_TOKEN requires 32..256 URL-safe characters"
    );
    let listener = TcpListener::bind(("127.0.0.1", port))
        .await
        .context("Manager bind")?;
    let identity =
        identity::Authority::open(Sha256::digest(format!("Bearer {token}")).into()).await?;
    let connect = rt
        .accounts
        .pool
        .connect_options()
        .as_ref()
        .clone()
        .application_name("ofsf-manager")
        .options([
            ("statement_timeout", "3s"),
            ("lock_timeout", "1s"),
            ("idle_in_transaction_session_timeout", "8s"),
        ]);
    let pool = || {
        rt.accounts.pool.options().clone()
            .max_connections(2)
            .acquire_timeout(Duration::from_secs(2))
    };
    let write = pool().connect_lazy_with(connect.clone());
    let read = pool().connect_lazy_with(connect.options([("default_transaction_read_only", "on")]));
    let service = Arc::new(protocol::Service {
        reader: status::Manager::new(rt, read, admission),
        identity,
        write,
        port,
        shutdown,
    });
    Ok(Some(ManagerListener { listener, service }))
}

pub(crate) async fn serve(manager: Option<ManagerListener>, mut stop: watch::Receiver<bool>) -> Result<()> {
    let Some(ManagerListener { listener, service }) = manager else {
        let _ = stop.wait_for(|v| *v).await;
        return Ok(());
    };
    let slots = Arc::new(Semaphore::new(16));
    let mut clients = JoinSet::new();
    loop {
        tokio::select! {
            biased;
            _=stop.wait_for(|v|*v)=>break,
            Some(_)=clients.join_next(),if !clients.is_empty()=>{},
            accepted=listener.accept()=>{
                let(socket,_)=accepted?;
                let Ok(permit)=slots.clone().try_acquire_owned()else{continue};
                let service=service.clone();clients.spawn(async move{let _permit=permit;let _=protocol::client(socket,&service).await;});
            }
        }
    }
    drop(listener);
    // Requests admitted before the stop may still owe a commit, audit record and reply.
    while clients.join_next().await.is_some() {}
    Ok(())
}
