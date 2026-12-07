//! Native game load client. tests/rust_native_load.py owns the disposable DB.
#[allow(dead_code)]
#[path = "../src/proto.rs"]
mod pb;

use anyhow::{bail, ensure, Context, Result};
use prost::Message;
use serde_json::{json, Value};
use std::{
    env,
    net::{IpAddr, SocketAddr},
    sync::{Arc, OnceLock},
    time::Duration,
};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    net::TcpSocket,
    sync::{mpsc, watch, Semaphore},
    task::JoinSet,
    time::{sleep_until, timeout, Instant},
};

const KEY: &str = "native-load-setting";
const CAMPAIGN: &str = "LOAD-CAMPAIGN";
const MAX_BODY: usize = 2 * 1024 * 1024;
const BASE: u32 = 1_000_001;
static TLS:OnceLock<tokio_rustls::TlsConnector>=OnceLock::new();

async fn send(
    w: &mut (impl AsyncWrite + Unpin),
    kind: u32,
    id: u32,
    msg: impl Message,
) -> Result<()> {
    let body = msg.encode_to_vec();
    let h = pb::PacketHead {
        msg_id: kind,
        packet_id: id,
        body_len: body.len() as u32,
        ..Default::default()
    };
    let mut frame = Vec::with_capacity(2 + h.encoded_len() + body.len());
    frame.extend_from_slice(&(h.encoded_len() as u16).to_be_bytes());
    h.encode(&mut frame)?;
    frame.extend_from_slice(&body);
    w.write_all(&frame).await?;
    Ok(())
}

struct Input<R> {
    reader: BufReader<R>,
    next_seq: u32,
}
impl<R: AsyncRead + Unpin> Input<R> {
    async fn frame(&mut self) -> Result<(pb::PacketHead, Vec<u8>)> {
        let n = self.reader.read_u16().await? as usize;
        ensure!((1..=128).contains(&n), "unexpected header length");
        let mut head = [0u8; 128];
        self.reader.read_exact(&mut head[..n]).await?;
        let h = pb::PacketHead::decode(&head[..n])?;
        ensure!(
            h.body_len as usize <= MAX_BODY && h.flag == 0,
            "unexpected server framing"
        );
        if matches!(h.msg_id, 1002 | 1004 | 1006 | 1008) {
            ensure!(h.seq_id == 0, "numbered control reply");
        } else {
            ensure!(
                h.seq_id == self.next_seq,
                "sequence mismatch: expected {}, received {}",
                self.next_seq,
                h.seq_id
            );
            self.next_seq = self.next_seq.wrapping_add(1).max(1);
        }
        let mut body = vec![0; h.body_len as usize];
        self.reader.read_exact(&mut body).await?;
        Ok((h, body))
    }
    async fn reply(&mut self, kind: u32, id: u32) -> Result<Vec<u8>> {
        loop {
            let (h, body) = self.frame().await?;
            if h.msg_id == kind && h.packet_id == id {
                return Ok(body);
            }
            if h.msg_id==4538 && h.packet_id==3 {
                let cap=pb::PetWarehouseLimitNotice::decode(body.as_slice())?;
                ensure!(cap.status==1 && cap.warehouse_limit>0,"invalid login pet warehouse");
                continue;
            }
            ensure!(
                h.packet_id == 0 || h.msg_id == 1008 || (h.msg_id == 1931 && h.packet_id == 3),
                "unexpected reply {} id {}",
                h.msg_id,
                h.packet_id
            );
        }
    }
}

#[derive(Clone, Copy)]
struct Config {
    burst: bool,
    campaign: bool,
    single: Option<usize>,
    addr: SocketAddr,
    source: IpAddr,
    first_port: u16,
    players: usize,
    group: usize,
    rounds: usize,
    rate: usize,
}

impl Config {
    fn turn_count(self) -> usize {
        self.rounds * if self.single.is_some() { 1 } else { 3 }
    }
    fn op(self, i: usize, turn: usize) -> usize {
        self.single.unwrap_or_else(|| operation(i,turn))
    }
    fn round(self, turn: usize) -> usize {
        if self.single.is_some() {
            turn
        } else {
            turn / 3
        }
    }
}

// Vary operation order across players while a GET always follows its own SET.
fn operation(i: usize, turn: usize) -> usize {
    [[0, 1, 2], [1, 0, 2], [1, 2, 0]][i % 3][turn % 3]
}
fn due(start: Instant, c: Config, i: usize, turn: usize) -> Instant {
    start + Duration::from_nanos(((turn * c.players + i) as u64) * 1_000_000_000 / c.rate as u64)
}
fn coordinate(i: usize, round: usize) -> i32 {
    ((i + 1) * 1000 + round + 1) as i32
}

#[derive(Default)]
struct Samples {
    actual: [Vec<u64>; 3],
    planned: [Vec<u64>; 3],
    lag: Vec<u64>,
    notices: usize,
    per_second: Vec<usize>,
}
impl Samples {
    fn append(&mut self, mut other: Self) {
        for i in 0..3 {
            self.actual[i].append(&mut other.actual[i]);
            self.planned[i].append(&mut other.planned[i]);
        }
        self.lag.append(&mut other.lag);
        self.notices += other.notices;
        if other.per_second.len() > self.per_second.len() {
            self.per_second.resize(other.per_second.len(), 0);
        }
        for (sum, n) in self.per_second.iter_mut().zip(other.per_second) {
            *sum += n;
        }
    }
}
type Starts = Vec<OnceLock<Instant>>;

async fn emit<W: AsyncWrite + Unpin>(
    w: &mut W,
    i: usize,
    c: Config,
    start: Instant,
    issued: &Starts,
) -> Result<()> {
    for (turn, stamp) in issued.iter().enumerate() {
        let when = due(start, c, i, turn);
        if when > Instant::now() {
            sleep_until(when).await;
        }
        let round = c.round(turn);
        let id = (100 + turn) as u32;
        let kind = c.op(i, turn);
        stamp.set(Instant::now()).expect("new sample");
        match kind {
            0 => {
                send(
                    w,
                    1203,
                    id,
                    pb::PlayerSceneRecordReq {
                        data: Some(pb::PlayerRecorderData {
                            char_recorder_data_lst: vec![pb::CharacterRecorderData {
                                char_id: 101001,
                                pos: Some(pb::Vector3 {
                                    x: coordinate(i, round),
                                    ..Default::default()
                                }),
                                ..Default::default()
                            }],
                            ..Default::default()
                        }),
                    },
                )
                .await?
            }
            1 => {
                send(
                    w,
                    1211,
                    id,
                    pb::SetArchiveInfoReq {
                        key: KEY.into(),
                        value: format!("{i}-{round}"),
                    },
                )
                .await?
            }
            _ => send(w, 1213, id, pb::GetArchiveInfoReq { key: KEY.into() }).await?,
        }
    }
    Ok(())
}

async fn observe<R: AsyncRead + Unpin>(
    r: &mut Input<R>,
    i: usize,
    c: Config,
    start: Instant,
    issued: &Starts,
) -> Result<Samples> {
    let mut out = Samples::default();
    let movement=c.single.is_none_or(|op|op==0);
    let mut notices = vec![false; if movement { c.group * c.rounds } else { 0 }];
    let mut replies = vec![false; c.turn_count()];
    let mut acknowledged = 0;
    while acknowledged < replies.len() || out.notices < notices.len() {
        let (h, bytes) = r.frame().await?;
        let received = Instant::now();
        let turn = match h.msg_id {
            1206 => {
                ensure!(
                    movement,
                    "unexpected movement in archive-only workload"
                );
                let notice = pb::PlayerSceneSyncDataNotice::decode(bytes.as_slice())?;
                ensure!(
                    notice.status == 1 && notice.data.len() == 1 && h.packet_id == 0,
                    "invalid move notice"
                );
                let source = &notice.data[0];
                let j = source
                    .player_id
                    .checked_sub(BASE)
                    .context("invalid source UID")? as usize;
                ensure!(
                    j / c.group == i / c.group && source.data.len() == 1,
                    "movement leaked outside room"
                );
                let chars = &source.data[0].char_recorder_data_lst;
                ensure!(
                    chars.len() == 1 && chars[0].char_id == 101001,
                    "incorrect movement actor"
                );
                let x = chars[0].pos.context("missing movement position")?.x;
                let round = usize::try_from(x - coordinate(j, 0)).context("unexpected position")?;
                ensure!(round < c.rounds, "unexpected movement round");
                let item = &mut notices[(j % c.group) * c.rounds + round];
                ensure!(!*item, "duplicate movement delivery");
                *item = true;
                out.notices += 1;
                if j != i {
                    continue;
                }
                if c.single.is_some(){round}else{round * 3 + (0..3).find(|&phase| operation(i, phase) == 0).unwrap()}
            }
            1212 | 1214 => {
                let turn = h
                    .packet_id
                    .checked_sub(100)
                    .context("unexpected reply ID")? as usize;
                ensure!(
                    turn < replies.len()
                        && ((h.msg_id == 1212 && c.op(i, turn) == 1)
                            || (h.msg_id == 1214 && c.op(i, turn) == 2)),
                    "wrong reply"
                );
                // SetArchiveInfoRsp and GetArchiveInfoRsp have the same wire schema.
                let reply = pb::GetArchiveInfoRsp::decode(bytes.as_slice())?;
                ensure!(
                    reply.status == 1
                        && reply.key == KEY
                        && reply.value == format!("{i}-{}", if c.single==Some(2){0}else{c.round(turn)}),
                    "setting mismatch on message {} turn {} round {} role {}: status {}, key {:?}, value {:?}",
                    h.msg_id, turn, c.round(turn), i, reply.status, reply.key, reply.value
                );
                turn
            }
            _ => {
                ensure!(
                    h.packet_id == 0 || h.msg_id == 1008,
                    "unexpected game reply {}",
                    h.msg_id
                );
                continue;
            }
        };
        ensure!(!replies[turn], "duplicate gameplay reply");
        replies[turn] = true;
        acknowledged += 1;
        let sent = *issued[turn].get().context("reply received before issue")?;
        let planned = due(start, c, i, turn);
        let op = c.op(i, turn);
        out.actual[op].push((received - sent).as_micros() as u64);
        out.planned[op].push((received - planned).as_micros() as u64);
        out.lag.push((sent - planned).as_micros() as u64);
        if c.single==Some(1) {
            let bucket = (received - start).as_secs() as usize;
            if out.per_second.len() <= bucket {
                out.per_second.resize(bucket + 1, 0);
            }
            out.per_second[bucket] += 1;
        }
    }
    Ok(out)
}

struct Control {
    room_ready: mpsc::UnboundedSender<usize>,
    fenced: mpsc::UnboundedSender<usize>,
    fence: watch::Receiver<bool>,
    begin: watch::Receiver<Option<Instant>>,
    release: watch::Receiver<bool>,
    admissions: Arc<Semaphore>,
}
async fn client(
    i: usize,
    token: String,
    c: Config,
    ctl: Control,
    done: mpsc::UnboundedSender<Samples>,
) -> Result<()> {
    let permit = ctl.admissions.clone().acquire_owned().await?;
    let socket = TcpSocket::new_v4()?;
    socket.set_nodelay(true)?;
    socket.set_send_buffer_size(16384)?;
    socket.set_recv_buffer_size(32768)?;
    socket.bind(SocketAddr::new(
        c.source,
        if c.first_port == 0 {
            0
        } else {
            c.first_port + i as u16
        },
    ))?;
    let stream = socket.connect(c.addr).await?;
    if let Some(connector)=TLS.get(){
        let mut tls=connector.connect("localhost".try_into()?,stream).await?;
        tls.write_all(b"OF-SF/1 GAME\n").await?;
        let (r,w)=tokio::io::split(tls);
        protocol(i,token,c,ctl,done,permit,r,w).await
    }else{
        let (r,w)=stream.into_split();
        protocol(i,token,c,ctl,done,permit,r,w).await
    }
}
#[allow(clippy::too_many_arguments)]
async fn protocol<R:AsyncRead+Unpin,W:AsyncWrite+Unpin>(i:usize,token:String,c:Config,mut ctl:Control,
    done:mpsc::UnboundedSender<Samples>,permit:tokio::sync::OwnedSemaphorePermit,r:R,mut w:W)->Result<()>{
    let mut r = Input {
        reader: BufReader::with_capacity(4096, r),
        next_seq: 1,
    };
    let uid = BASE + i as u32;
    send(
        &mut w,
        1001,
        1,
        pb::VerifyLoginTokenReq {
            login_token: token,
            ..Default::default()
        },
    )
    .await?;
    let auth = pb::VerifyLoginTokenRsp::decode(r.reply(1002, 1).await?.as_slice())?;
    ensure!(
        auth.status == 1 && auth.user_id == uid,
        "ticket verification failed"
    );
    send(
        &mut w,
        1003,
        2,
        pb::PlayerLoginReq {
            client_version: "native-load".into(),
            is_reconnect: true,
            ..Default::default()
        },
    )
    .await?;
    let login = pb::PlayerLoginRsp::decode(r.reply(1004, 2).await?.as_slice())?;
    ensure!(
        login.status == 1 && login.scene_id == 9999 && login.channel_id == 1 + (i / c.group) as u32,
        "incorrect login location"
    );
    send(&mut w, 1005, 3, pb::PlayerMainDataReq {}).await?;
    let main = pb::PlayerMainDataRsp::decode(r.reply(1006, 3).await?.as_slice())?;
    ensure!(
        main.status == 1 && main.player_id == uid && !main.characters.is_empty(),
        "missing main character"
    );
    let scene = pb::SceneDataNotice::decode(r.reply(1016, 0).await?.as_slice())?;
    let view = scene.data.context("missing scene")?;
    ensure!(
        view.scene_id == 9999 && view.channel_id == login.channel_id,
        "wrong room"
    );
    drop(permit);
    ctl.room_ready.send(i)?;
    loop {
        let ready = timeout(Duration::from_secs(15), async {
            ctl.fence.wait_for(|go| *go).await.map(|_| ())
        })
        .await;
        if let Ok(result) = ready {
            result?;
            break;
        }
        send(&mut w, 1007, 9000, pb::PlayerPingReq::default()).await?;
    }
    send(&mut w, 1007, 9001, pb::PlayerPingReq::default()).await?;
    r.reply(1008, 9001).await?;
    ctl.fenced.send(i)?;
    let start = ctl.begin.wait_for(|v| v.is_some()).await?.expect("start");
    let samples = if c.burst {
        sleep_until(start).await;
        let sent = Instant::now();
        if c.campaign {
            send(&mut w, 2151, 100, pb::UseRedemptionCodeReq { code: CAMPAIGN.into() }).await?;
            let body = r.reply(2152, 100).await?;
            let reply = pb::UseRedemptionCodeRsp::decode(body.as_slice())?;
            ensure!(reply.status == 1 && reply.code == CAMPAIGN && reply.rewards.len() == 1,
                    "invalid campaign claim status {} rewards {}", reply.status, reply.rewards.len());
            let item = reply.rewards[0].main_item.as_ref().context("missing awarded item")?;
            ensure!(item.item_id == 101 && matches!(&item.item, Some(pb::item_info::Item::BaseItem(v)) if v.num==3),
                    "incorrect campaign award");
        } else {
            let request = pb::SetArchiveInfoReq { key: KEY.into(), value: format!("{i}-0") };
            send(&mut w, 1211, 100, request).await?;
            let body = r.reply(1212, 100).await?;
            let reply = pb::SetArchiveInfoRsp::decode(body.as_slice())?;
            ensure!(reply.status == 1 && reply.key == KEY && reply.value == format!("{i}-0"),
                    "invalid burst commit reply");
        }
        let received = Instant::now();
        let mut sample = Samples::default();
        sample.lag.push((sent - start).as_micros() as u64);
        sample.actual[1].push((received - sent).as_micros() as u64);
        sample.planned[1].push((received - start).as_micros() as u64);
        sample
    } else {
        let issued = (0..c.turn_count()).map(|_| OnceLock::new()).collect();
        tokio::try_join!(
            emit(&mut w, i, c, start, &issued),
            observe(&mut r, i, c, start, &issued)
        )?
        .1
    };
    done.send(samples)
        .map_err(|_| anyhow::anyhow!("sample receiver closed"))?;
    ctl.release.wait_for(|go| *go).await?;
    Ok(())
}

fn percentiles(data: &mut [u64]) -> Value {
    data.sort_unstable();
    let q = |n: usize| data[(n * data.len()).div_ceil(100) - 1] as f64 / 1000.;
    json!({"p50":q(50),"p95":q(95),"p99":q(99),"max":*data.last().unwrap() as f64/1000.})
}

async fn run() -> Result<Value> {
    if let Some(path)=env::var_os("OFSF_BENCH_CA"){
        let mut pem=std::io::BufReader::new(std::fs::File::open(path)?);
        let mut roots=tokio_rustls::rustls::RootCertStore::empty();
        for entry in rustls_pemfile::certs(&mut pem){roots.add(entry?)?;}
        let cfg=tokio_rustls::rustls::ClientConfig::builder().with_root_certificates(roots).with_no_client_auth();
        TLS.set(tokio_rustls::TlsConnector::from(Arc::new(cfg))).ok().context("TLS already configured")?;
    }
    let a: Vec<String> = env::args().skip(1).collect();
    ensure!(
        a.len() == 8 || (a.len()==9 && matches!(a[8].as_str(),"burst"|"campaign"|"writes"|"reads"|"movement")),
        "native_load GAME_ADDR TICKETS_FILE GROUP ROUNDS RATE ADMISSIONS SOURCE_IP FIRST_PORT [burst|campaign|writes|reads|movement]"
    );
    let tickets = std::fs::read_to_string(&a[1])?;
    let tokens = tickets.lines().map(str::to_owned).collect::<Vec<_>>();
    let c = Config {
        burst: a.get(8).is_some_and(|s| matches!(s.as_str(),"burst"|"campaign")),
        campaign: a.get(8).is_some_and(|s| s == "campaign"),
        single: a.get(8).and_then(|s|["movement","writes","reads"].iter().position(|v|*v==s)),
        addr: a[0].parse()?,
        players: tokens.len(),
        group: a[2].parse()?,
        rounds: a[3].parse()?,
        rate: a[4].parse()?,
        source: a[6].parse()?,
        first_port: a[7].parse()?,
    };
    let batch: usize = a[5].parse()?;
    ensure!(
        c.group >= 1
            && c.players.is_multiple_of(c.group)
            && c.players > 0
            && c.players <= 30000
            && c.rounds > 0
            && c.rounds <= 500
            && c.rate > 0
            && batch > 0,
        "invalid benchmark dimensions"
    );
    ensure!(
        usize::from(c.first_port) + c.players <= 65536,
        "source ports exceed available range"
    );
    let (ready_tx, mut ready) = mpsc::unbounded_channel();
    let (fenced_tx, mut fenced) = mpsc::unbounded_channel();
    let (done_tx, mut done) = mpsc::unbounded_channel();
    let (fence, fence_rx) = watch::channel(false);
    let (begin, begin_rx) = watch::channel(None);
    let (release, release_rx) = watch::channel(false);
    let admissions = Arc::new(Semaphore::new(batch));
    let mut clients = JoinSet::new();
    let boot = Instant::now();
    for (i, token) in tokens.into_iter().enumerate() {
        let ctl = Control {
            room_ready: ready_tx.clone(),
            fenced: fenced_tx.clone(),
            fence: fence_rx.clone(),
            begin: begin_rx.clone(),
            release: release_rx.clone(),
            admissions: admissions.clone(),
        };
        let tx = done_tx.clone();
        clients.spawn(async move {
            client(i, token, c, ctl, tx)
                .await
                .with_context(|| format!("role {i}"))
        });
    }
    let mut admitted = 0;
    let result = tokio::select! {
        answer=async {
            for _ in 0..c.players {
                ready.recv().await.context("login reports closed")?; admitted+=1;
                if admitted%1000==0 {eprintln!("native roles in scene: {admitted}/{}",c.players);}
            }
            let admission=boot.elapsed();
            fence.send(true)?;
            for _ in 0..c.players {fenced.recv().await.context("fence missing")?;}
            let start=Instant::now()+Duration::from_millis(50);
            begin.send(Some(start))?;
            let mut all=Samples::default();
            for _ in 0..c.players {all.append(done.recv().await.context("reports missing")?);}
            let elapsed=start.elapsed().as_secs_f64();
            if c.burst {
                ensure!(all.planned[1].len()==c.players,"missing burst ACKs");
                let within_second=all.planned[1].iter().filter(|&&us|us<=1_000_000).count();
                let label=if c.campaign {"campaign_claim"} else {"set"};
                return Ok(json!({"mode":if c.campaign {"simultaneous-campaign"}else{"simultaneous-set"},"players":admitted,"room_size":c.group,
                                 "completed_requests":c.players,"verified_movement_deliveries":0,
                                 "steady_seconds":elapsed,"actual_rps":(c.players as f64/elapsed).round(),
                                 "admission_seconds":admission.as_secs_f64(),"committed_within_one_second":within_second,
                                 "latency":{(label):{"actual_ms":percentiles(&mut all.actual[1]),"scheduled_ms":percentiles(&mut all.planned[1])}},
                                 "send_lag_ms":percentiles(&mut all.lag)}));
            }
            let ops=c.players*c.turn_count();
            let names=["movement","set","get"];
            let mut measured=json!({});
            for (j,name) in names.iter().enumerate() {
                if c.single.is_some_and(|op|op!=j) {continue;}
                ensure!(all.actual[j].len()==c.players*c.rounds,"missing acknowledgments");
                measured[*name]=json!({"actual_ms":percentiles(&mut all.actual[j]),"scheduled_ms":percentiles(&mut all.planned[j])});
            }
            ensure!(all.notices==if c.single.is_none_or(|op|op==0) {c.group*c.players*c.rounds} else {0},"incomplete movement broadcasts");
            let mut summary=json!({"players":admitted,"room_size":c.group,"rounds":c.rounds,"target_rps":c.rate,
                      "completed_requests":ops,"actual_rps":(ops as f64/elapsed).round(),"steady_seconds":elapsed,
                      "admission_seconds":admission.as_secs_f64(),"verified_movement_deliveries":all.notices,
                      "send_lag_ms":percentiles(&mut all.lag),"latency":measured});
            if let Some(op)=c.single {
                summary["mode"]=json!(["paced-movement","paced-sets","database-reads"][op]);
                if op==1 {summary["commit_ack_per_second"]=json!(all.per_second);}
            }
            Ok(summary)
        } => answer,
        joined=clients.join_next()=> {
            joined.context("no clients")???;
            bail!("client exited before receiving release");
        }
    };
    release.send_replace(true);
    while let Some(completion) = clients.join_next().await {
        completion??;
    }
    result
}

#[tokio::main(flavor = "multi_thread", worker_threads = 4)]
async fn main() -> Result<()> {
    let result = timeout(Duration::from_secs(900), run()).await??;
    println!("{}", serde_json::to_string_pretty(&result)?);
    Ok(())
}
