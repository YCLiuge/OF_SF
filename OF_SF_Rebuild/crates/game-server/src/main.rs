mod accounts;
mod auth;
mod catalog;
mod economy;
mod dungeon;
mod gateway_key;
mod http;
mod housing;
mod import;
mod identities;
mod management;
mod message_ids;
mod mods;
mod multiplayer;
mod network;
mod profile;
#[allow(dead_code, clippy::all)]
mod proto;
mod progress;
mod runtime;
mod routes;
mod scene;
mod settings;
mod social;
mod story;
mod telemetry;
mod training;
mod wire;

use anyhow::{Context, Result};
use std::{env, sync::Arc, time::Duration};
use sqlx::postgres::{PgConnectOptions,PgPoolOptions};
use tokio::{net::TcpListener, sync::watch};

fn main() -> Result<()> {
    match env::args_os().nth(1).as_deref().and_then(std::ffi::OsStr::to_str){
        Some("--help")=>{println!("{}",settings::HELP);return Ok(())}
        Some("content")=>return catalog::command(env::args_os().skip(2)),
        Some("create-player")=>return tokio::runtime::Builder::new_current_thread().enable_all().build()?.block_on(management::profile_issue::create(env::args_os().skip(2))),
        Some("--list-routes")=>{println!("{}",routes::manifest());return Ok(())}
        Some("federation-check")=>return tokio::runtime::Builder::new_current_thread().enable_all().build()?.block_on(rebuild_world::check(env::args_os().skip(2))),
        Some(cmd @ ("recover-fishing-level" | "fishing-rod-proof" | "recover-fishing-rods")) =>
            return tokio::runtime::Builder::new_current_thread().enable_all().build()?
                .block_on(accounts::import::fishing_recovery::command(cmd, env::args_os().skip(2))),
        Some(cmd @ ("--bind-sdk"|"--unbind-sdk"|"bind-sdk"|"unbind-sdk"))=>return tokio::runtime::Builder::new_current_thread().enable_all().build()?.block_on(accounts::sdk::command(env::args_os().skip(2),cmd.trim_start_matches('-')=="unbind-sdk")),
        Some("--offline-operation")=>return tokio::runtime::Builder::new_current_thread().enable_all().build()?.block_on(management::offline_command(env::args_os().skip(2))),
        Some("issue-profile"|"export-player")=>return tokio::runtime::Builder::new_current_thread().enable_all().build()?.block_on(management::offline_command(env::args_os().skip(1))),
        _=>()
    }
    let config=settings::Settings::parse(env::args().skip(1))?;
    let workers=settings::Workers::configured(config.workers.as_deref())?;
    if config.info {println!("{}",serde_json::to_string(&workers)?);return Ok(())}
    tokio::runtime::Builder::new_multi_thread().worker_threads(workers.worker_threads)
        .enable_all().build()?.block_on(run(config, workers))
}
async fn run(settings:settings::Settings,workers:settings::Workers) -> Result<()> {
    let settings::Settings{game,api,capacity,connections,import,public,cert,key,resources,..}=settings;
    let explicit_limit=capacity.is_some();
    let mut limit=capacity.unwrap_or(16384);
    anyhow::ensure!(connections > 0 && limit > 0, "connection limits must be positive");
    anyhow::ensure!(api.ip().is_loopback() && game.ip().is_loopback(), "use the TLS gateway for public connections");
    let mut options:PgConnectOptions=env::var("OFSF_DATABASE_URL").context("set OFSF_DATABASE_URL")?.parse()?;
    if !import {options=options.options([("statement_timeout","12s"),("lock_timeout","4s"),("idle_in_transaction_session_timeout","20s")]);}
    let db = PgPoolOptions::new().max_connections(connections).acquire_timeout(Duration::from_secs(10))
        .connect_with(options).await?;
    let mut lease=db.acquire().await?.detach();
    let acquired:bool=sqlx::query_scalar("SELECT pg_try_advisory_lock(6177445104)").fetch_one(&mut lease).await?;
    anyhow::ensure!(acquired,"another game server owns this realm database");
    if import {
        anyhow::ensure!(public.is_none() && cert.is_none() && key.is_none(), "offline import does not take TLS listener options");
        return import::read(&db,&mut lease,&resources).await;
    }
    import::ensure_ready(&db).await?;
    let source_key = gateway_key::load(&db).await?;
    let gateway=match (public,cert,key) {
        (Some(address),Some(cert),Some(key))=>Some((TcpListener::bind(address).await?,rebuild_gateway::tls(&cert,&key).map_err(anyhow::Error::from_boxed)?)),
        (None,None,None)=>None,
        _=>anyhow::bail!("provide --tls-listen, --cert and --key together"),
    };
    accounts::seats::configure(game,api)?;
    let runtime = Arc::new(runtime::Runtime::open(db, &resources).await?);
    accounts::sdk::configure(&runtime.accounts.pool,game.ip()).await?;
    runtime.refresh_abyss().await?;
    management::calendar::reload(&runtime.accounts.pool).await?;
    management::resources::load(&runtime.accounts.pool).await?;
    // The restart completes the original two-minute maintenance announcement.
    sqlx::query("DELETE FROM of_native_update_warning WHERE singleton").execute(&runtime.accounts.pool).await?;
    if !explicit_limit {
        if let Some(saved)=sqlx::query_scalar::<_,i32>("SELECT lim FROM of_native_capacity WHERE singleton").fetch_optional(&runtime.accounts.pool).await?{limit=saved as usize}
    }
    let admissions=rebuild_gateway::Admission::new(limit,128);
    let game_socket = TcpListener::bind(game).await?;
    let http_socket = TcpListener::bind(api).await?;
    let (stop, watch) = watch::channel(false);
    let world_tasks=scene::federation::start(runtime.clone(),watch.clone()).await?;
    // Keep a shared lease through shutdown. A second server or maintenance job needs the
    // exclusive lease; a running operator may provision a role using the compatible shared mode.
    sqlx::query("SELECT pg_advisory_lock_shared(6177445104)").execute(&mut lease).await?;
    sqlx::query("SELECT pg_advisory_unlock(6177445104)").execute(&mut lease).await?;
    let rounds_task=tokio::spawn(multiplayer::service()?.maintain(runtime.clone(),watch.clone()));
    let snapshot_task=tokio::spawn(runtime.clone().maintain(watch.clone()));
    println!("Rust game={} http={} connections={limit} postgres_pool={connections} workers={} worker_source={} logical_cpus={}", game_socket.local_addr()?, http_socket.local_addr()?,workers.worker_threads,workers.source,workers.logical_cpus);
    let game_socket_port=game_socket.local_addr()?.port();
    let actual_http=http_socket.local_addr()?;
    let mut gateway_stop=watch.clone();
    let tls_admission=admissions.clone();
    let game_sessions=network::Server::shared(&admissions);
    let public_sessions=game_sessions.clone();
    let public_runtime=runtime.clone();
    let public_stop=watch.clone();
    let gateway=async move{
        if let Some((listener,tls))=gateway{
            rebuild_gateway::serve_with_game(listener,tls,actual_http,source_key,tls_admission.clone(),async move{let _=gateway_stop.changed().await;},move |read,write|{
                network::serve_tls(read,write,public_runtime.clone(),public_sessions.clone(),tls_admission.clone(),public_stop.clone())
            }).await
        }else{
            let _=gateway_stop.changed().await;Ok(())
        }
    };
    let game = network::serve_tcp(game_socket, runtime.clone(), game_sessions, admissions.clone(), watch.clone());
    let admin_stop=Arc::new(tokio::sync::Notify::new());
    let manager=management::serve(runtime.clone(),admissions,watch.clone(),admin_stop.clone());
    let api = http::serve(http_socket, runtime.clone(), watch, game_socket_port,source_key);
    tokio::pin!(game, api,gateway,manager);
    tokio::select! {
        r = &mut game => {r?; anyhow::bail!("game listener stopped unexpectedly")}
        r = &mut api => {r?; anyhow::bail!("account listener stopped unexpectedly")}
        r = &mut gateway => {r?; anyhow::bail!("TLS listener stopped unexpectedly")}
        r = &mut manager => {r?; anyhow::bail!("management listener stopped unexpectedly")}
        _ = async { loop {
            tokio::time::sleep(Duration::from_secs(2)).await;
            if !matches!(tokio::time::timeout(Duration::from_secs(4),sqlx::query("SELECT 1").execute(&mut lease)).await,Ok(Ok(_))){break}
        }} => anyhow::bail!("lost PostgreSQL realm ownership"),
        _ = admin_stop.notified() => {}
        r = shutdown_signal() => {r?}
    }
    stop.send_replace(true);
    let (g,h,t,m) = tokio::join!(game,api,gateway,manager);
    g?;
    h?;
    t?;
    m?;
    rounds_task.await?;
    snapshot_task.await?;
    for task in world_tasks {task.await??;}
    Ok(())
}

async fn shutdown_signal()->std::io::Result<()>{
    #[cfg(unix)] {
        use tokio::signal::unix::{signal,SignalKind};
        let mut terminate=signal(SignalKind::terminate())?;
        tokio::select!{r=tokio::signal::ctrl_c()=>r,_=terminate.recv()=>Ok(())}
    }
    #[cfg(windows)] {
        let mut close=tokio::signal::windows::ctrl_break()?;
        tokio::select!{r=tokio::signal::ctrl_c()=>r,_=close.recv()=>Ok(())}
    }
}
