use super::*;
use sqlx::PgPool;
use tokio::sync::{mpsc, oneshot};
use unicode_normalization::UnicodeNormalization;

#[derive(Clone, Copy)]
struct Stream {
    kind: i32,
    room: i64,
    sub: i64,
}
struct Append {
    stream: Stream,
    peer: Peer,
    target: u32,
    message: pb::ChatMsgData,
    result: oneshot::Sender<anyhow::Result<(i32, pb::ChatMsgData)>>,
    published: oneshot::Receiver<()>,
}
enum Command {
    Send(Append),
    Reserve(oneshot::Sender<()>, oneshot::Receiver<()>),
}
enum Publication {
    Message(Append, anyhow::Result<i32>),
    Barrier(
        oneshot::Sender<()>,
        oneshot::Receiver<()>,
        oneshot::Sender<()>,
    ),
}
pub struct ChatStore {
    db: PgPool,
    lanes: Vec<mpsc::Sender<Command>>,
    publishers: Vec<mpsc::Sender<Publication>>,
}

fn clean(s: &str) -> Option<String> {
    let clean = s.replacen("\r\n", "", 1);
    let clean = clean.trim().replace(['\u{200b}', '\u{feff}'], "");
    let clean: String = clean.nfc().collect();
    let lower = clean.to_ascii_lowercase();
    if clean.encode_utf16().count() > 180
        || clean.chars().any(char::is_control)
        || [
            "ofk_",
            "oft_",
            "ofp_",
            "ofh_",
            "bearer ",
            "authorization:",
            "login_token=",
            "access_token=",
        ]
        .iter()
        .any(|s| lower.contains(*s))
    {
        return None;
    }
    Some(clean.replace('<', "＜").replace('>', "＞"))
}

pub(crate) fn pet_name(p:&Peer,input:&str)->Option<String>{
    if input.chars().count()>182||!p.permits_profile_text(input){return None}
    let mut text=input.to_string();
    if let Some(offset)=text.find(['\r','\n']){let count=if text.as_bytes().get(offset..offset+2)==Some(b"\r\n"){2}else{1};text.replace_range(offset..offset+count,"");}
    if text.chars().count()>180{return None}
    let text=text.replace(['\u{200b}','\u{feff}'],"");
    if !p.permits_profile_text(&text){return None}
    let name = clean(&text).filter(|s| !s.is_empty())?;
    let compact = name.replace('_', "");
    if compact.parse::<f64>().is_ok()||name.chars().all(char::is_numeric){return None}
    Some(name)
}
impl ChatStore {
    pub async fn open(db: PgPool) -> anyhow::Result<Self> {
        sqlx::raw_sql(include_str!("chat.sql")).execute(&db).await?;
        let mut lanes = Vec::new();
        let mut publishers = Vec::new();
        // Stream hashing preserves channel order. Database work and ordered
        // fanout have separate bounded queues; neither holds a room lock over I/O.
        for _ in 0..64 {
            let (tx, rx) = mpsc::channel::<Command>(128);
            let (publish, out) = mpsc::channel::<Publication>(128);
            publishers.push(publish.clone());
            tokio::spawn(Self::writer(db.clone(), rx, publish));
            tokio::spawn(Self::publisher(out));
            lanes.push(tx);
        }
        Ok(Self {
            db,
            lanes,
            publishers,
        })
    }
    pub fn queue_usage(&self) -> (usize, usize) {
        let input = self
            .lanes
            .iter()
            .map(|q| (q.max_capacity() - q.capacity(), q.max_capacity()));
        let output = self
            .publishers
            .iter()
            .map(|q| (q.max_capacity() - q.capacity(), q.max_capacity()));
        input
            .chain(output)
            .fold((0, 0), |(used, limit), (n, c)| (used + n, limit + c))
    }
    async fn publisher(mut incoming: mpsc::Receiver<Publication>) {
        while let Some(item) = incoming.recv().await {
            match item {
                Publication::Message(job, status) => {
                    let _ = job.result.send(status.map(|s| (s, job.message)));
                    let _ = job.published.await;
                }
                Publication::Barrier(ready, finished, release) => {
                    let _ = ready.send(());
                    let _ = finished.await;
                    let _ = release.send(());
                }
            }
        }
    }
    async fn writer(db: PgPool, mut rx: mpsc::Receiver<Command>, out: mpsc::Sender<Publication>) {
        let mut pending = None;
        loop {
            let cmd = match pending.take() {
                Some(cmd) => cmd,
                None => match rx.recv().await {
                    Some(cmd) => cmd,
                    None => break,
                },
            };
            match cmd {
                Command::Reserve(ready, finished) => {
                    let (release, done) = oneshot::channel();
                    if out
                        .send(Publication::Barrier(ready, finished, release))
                        .await
                        .is_err()
                    {
                        break;
                    }
                    let _ = done.await;
                }
                Command::Send(first) => {
                    let mut jobs = vec![first];
                    // Take only already queued work. A lone message never pays a batch timer.
                    while jobs.len() < 32 {
                        match rx.try_recv() {
                            Ok(Command::Send(job)) => jobs.push(job),
                            Ok(barrier) => {
                                pending = Some(barrier);
                                break;
                            }
                            Err(_) => break,
                        }
                    }
                    let statuses = match Self::batch(&db, &mut jobs).await {
                        Ok(codes) => codes.into_iter().map(Ok).collect::<Vec<_>>(),
                        Err(e) => (0..jobs.len())
                            .map(|_| Err(anyhow::anyhow!("{e:#}")))
                            .collect(),
                    };
                    for (job, status) in jobs.into_iter().zip(statuses) {
                        if out.send(Publication::Message(job, status)).await.is_err() {
                            return;
                        }
                    }
                }
            }
        }
    }
    async fn batch(db: &PgPool, jobs: &mut [Append]) -> anyhow::Result<Vec<i32>> {
        let mut tx = db.begin().await?;
        let authors = jobs
            .iter()
            .map(|j| i64::from(j.peer.player.uid))
            .collect::<Vec<_>>();
        // A role may also be active in another stripe. Acquire all author rows
        // in a common order before checking credentials and per-author cooldowns.
        let rows=sqlx::query_as::<_,(i64,i64,String,i64)>("SELECT uid,epoch,name,head FROM of_native_players WHERE uid=ANY($1) ORDER BY uid FOR NO KEY UPDATE")
            .bind(authors).fetch_all(&mut *tx).await?;
        let authors: HashMap<_, _> = rows
            .into_iter()
            .map(|(uid, epoch, name, head)| ((uid, epoch), (name, head)))
            .collect();
        let mut statuses = Vec::with_capacity(jobs.len());
        for job in jobs {
            if let Some((name, head)) =
                authors.get(&(i64::from(job.peer.player.uid), job.peer.player.epoch))
            {
                job.message.name.clone_from(name);
                job.message.head = *head as u32;
                let status=Self::append(&mut tx, job).await?;
                if status==1 && job.message.expression!=0{
                    let frames=crate::economy::prayer::record_one(&mut tx,i64::from(job.peer.player.uid),74,&[],1,Some(522001)).await?;
                    crate::economy::prayer::queue(&mut tx,&job.peer,frames).await?;
                }
                statuses.push(status);
            } else {
                statuses.push(2)
            }
        }
        tx.commit().await?;
        Ok(statuses)
    }
    async fn append(tx: &mut sqlx::PgConnection, job: &Append) -> anyhow::Result<i32> {
        let uid = i64::from(job.peer.player.uid);
        let expression = job.message.expression;
        if expression != 0 && !emotes::unlocked(tx, uid, expression).await? {
            return Ok(pb::StatusCode::CfgNotFound as i32);
        }
        let st = job.stream;
        if st.kind == 2 {
            let found =
                sqlx::query_scalar::<_, i32>("SELECT 1 FROM of_native_players WHERE uid=$1")
                    .bind(i64::from(job.target))
                    .fetch_optional(&mut *tx)
                    .await?;
            if found.is_none() || uid == i64::from(job.target) {
                return Ok(11);
            }
            let blocked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM of_native_friends WHERE status=3 AND ((owner=$1 AND other_uid=$2) OR (owner=$2 AND other_uid=$1)))")
                .bind(uid).bind(i64::from(job.target)).fetch_one(&mut *tx).await?;
            if blocked {
                return Ok(790);
            }
        }
        let now = job.message.send_time;
        let interval = if st.kind == 1 { 3000 } else { 1000 };
        let recent: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT FROM of_native_messages WHERE sender=$1 AND kind=$2 AND sent>$3)",
        )
        .bind(uid)
        .bind(st.kind)
        .bind(now - interval)
        .fetch_one(&mut *tx)
        .await?;
        if recent {
            return Ok(3);
        }
        if st.kind != 2 {
            let same: i64 = sqlx::query_scalar("SELECT count(*) FROM of_native_messages WHERE sender=$1 AND kind=$2 AND room=$3 AND subroom=$4 AND sent>$5 AND content=$6 AND expression=$7")
                .bind(uid).bind(st.kind).bind(st.room).bind(st.sub).bind(now-90000)
                .bind(&job.message.text).bind(i64::from(expression)).fetch_one(&mut *tx).await?;
            if same >= 3 {
                return Ok(3);
            }
        }
        let seq:i64=sqlx::query_scalar("INSERT INTO of_native_messages(kind,room,subroom,sender,sent,body,content,expression) VALUES($1,$2,$3,$4,$5,$6,$7,$8) RETURNING seq")
            .bind(st.kind).bind(st.room).bind(st.sub).bind(uid).bind(now).bind(job.message.encode_to_vec())
            .bind(&job.message.text).bind(i64::from(expression)).fetch_one(&mut *tx).await?;
        if st.kind == 2 {
            for (a, b, seen) in [
                (uid, i64::from(job.target), seq),
                (i64::from(job.target), uid, 0),
            ] {
                sqlx::query("INSERT INTO of_native_chat_contacts VALUES($1,$2,$3,$4) ON CONFLICT(owner_uid,peer_uid) DO UPDATE SET latest=greatest(of_native_chat_contacts.latest,EXCLUDED.latest),seen=greatest(of_native_chat_contacts.seen,EXCLUDED.seen)")
                    .bind(a).bind(b).bind(seq).bind(seen).execute(&mut *tx).await?;
            }
        }
        sqlx::query("DELETE FROM of_native_messages WHERE seq IN (SELECT seq FROM of_native_messages WHERE kind=$1 AND room=$2 AND subroom=$3 ORDER BY seq DESC OFFSET 100)")
            .bind(st.kind).bind(st.room).bind(st.sub).execute(&mut *tx).await?;
        Ok(1)
    }
    fn stream(scene: &Scene, peer: &Peer, kind: i32, target: u32) -> io::Result<Stream> {
        let entry = scene.entry(peer)?;
        let cursor = entry.cursor.lock().unwrap();
        let uid = i64::from(peer.player.uid);
        let target = i64::from(target);
        let (room, sub) = match kind {
            0 => {
                let ((_, channel), _) = cursor.location.as_ref().ok_or_else(gone)?;
                (i64::from(*channel), 0)
            }
            1 => (i64::from(cursor.world), 0),
            _ => (uid.min(target), uid.max(target)),
        };
        Ok(Stream { kind, room, sub })
    }
    async fn history(&self, st: Stream) -> anyhow::Result<Vec<(i64, pb::ChatMsgData)>> {
        let rows:Vec<(i64,Vec<u8>)>=sqlx::query_as("SELECT seq,body FROM of_native_messages WHERE kind=$1 AND room=$2 AND subroom=$3 ORDER BY seq DESC LIMIT 100")
            .bind(st.kind).bind(st.room).bind(st.sub).fetch_all(&self.db).await?;
        rows.into_iter()
            .map(|(seq, body)| {
                let mut message = pb::ChatMsgData::decode(body.as_slice())?;
                emotes::display(&mut message);
                Ok((seq, message))
            })
            .collect()
    }
    fn lane(&self, st: Stream) -> &mpsc::Sender<Command> {
        let idx =
            (st.room.wrapping_mul(31) ^ st.sub ^ i64::from(st.kind)) as usize % self.lanes.len();
        &self.lanes[idx]
    }
    pub(super) async fn enqueue(
        &self,
        scene: &Scene,
        peer: &Peer,
        kind: i32,
        target: u32,
        text: String,
        expression: u32,
    ) -> anyhow::Result<(
        oneshot::Receiver<anyhow::Result<(i32, pb::ChatMsgData)>>,
        oneshot::Sender<()>,
    )> {
        let stream = Self::stream(scene, peer, kind, target)?;
        let (reply, pending) = oneshot::channel();
        let (permit, published) = oneshot::channel();
        self.lane(stream)
            .send(Command::Send(Append {
                stream,
                peer: peer.clone(),
                target,
                message: pb::ChatMsgData {
                    player_id: peer.player.uid,
                    text,
                    expression,
                    send_time: millis(),
                    ..Default::default()
                },
                result: reply,
                published,
            }))
            .await
            .map_err(|_| io::Error::from(io::ErrorKind::BrokenPipe))?;
        Ok((pending, permit))
    }
    pub async fn sync_public(&self, scene: &Scene, peer: &Peer, kind: i32) -> anyhow::Result<()> {
        let st = Self::stream(scene, peer, kind, 0)?;
        let group = scene.chat_channel(st.room as u32, kind == 1);
        if group.lock().unwrap().restored {
            return Ok(());
        }
        let (ready, turn) = oneshot::channel();
        let (permit, finished) = oneshot::channel();
        self.lane(st)
            .send(Command::Reserve(ready, finished))
            .await
            .map_err(|_| gone())?;
        turn.await?;
        if group.lock().unwrap().restored {
            return Ok(());
        }
        let stored = self
            .history(st)
            .await?
            .into_iter()
            .rev()
            .map(|(_, m)| m)
            .collect();
        let mut channel = group.lock().unwrap();
        if channel.history != stored {
            channel.history = stored;
            // Peers can concurrently join the same initially cold channel while
            // this query runs. Every subscribed viewer must get its restored transcript.
            let body = wire(pb::ChatMsgRecordInitNotice {
                status: 1,
                r#type: kind,
                msg: channel.history.iter().cloned().collect(),
            });
            for viewer in channel.members.values() {
                offer(viewer, 1938, &body)
            }
        }
        channel.restored = true;
        drop(channel);
        drop(permit);
        Ok(())
    }
    /// Restore retained transcripts and unread DM indicators after native scene initialization.
    pub async fn sync(&self, scene: &Scene, peer: &Peer) -> anyhow::Result<()> {
        self.sync_public(scene, peer, 0).await?;
        self.sync_public(scene, peer, 1).await?;
        let rows:Vec<(i64,String,i64,bool)>=sqlx::query_as("SELECT p.uid,p.name,p.head,c.latest>c.seen FROM of_native_chat_contacts c JOIN of_native_players p ON p.uid=c.peer_uid WHERE c.owner_uid=$1 ORDER BY c.latest DESC LIMIT 100")
            .bind(i64::from(peer.player.uid)).fetch_all(&self.db).await?;
        if !rows.is_empty() {
            let contacts = rows
                .into_iter()
                .map(|(uid, name, head, is_new_msg)| pb::PrivateChatOffline {
                    player_id: uid as u32,
                    name,
                    head: head as u32,
                    is_new_msg,
                    ..Default::default()
                })
                .collect();
            peer.send(
                2012,
                0,
                wire(pb::PrivateChatOfflineNotice {
                    status: 1,
                    offline_msg: contacts,
                }),
            )?;
        }
        Ok(())
    }
    pub async fn handle(
        &self,
        scene: &Scene,
        peer: &Peer,
        packet: &Packet,
    ) -> anyhow::Result<bool> {
        if packet.msg_id == 1930 {
            let channel = pb::ChangeChatChannelReq::decode(packet.body.clone())?.channel_id;
            if world_channel(channel) {
                scene.entry(peer)?;
                let affected = sqlx::query(
                    "UPDATE of_native_players SET world_chat=$3 WHERE uid=$1 AND epoch=$2",
                )
                .bind(i64::from(peer.player.uid))
                .bind(peer.player.epoch)
                .bind(channel as i32)
                .execute(&self.db)
                .await?;
                if affected.rows_affected() == 0 {
                    return Err(gone().into());
                }
            }
            scene.chat_switch(peer, channel, packet.packet_id)?;
            if world_channel(channel) {
                self.sync_public(scene, peer, 1).await?
            }
            return Ok(true);
        }
        if packet.msg_id == 2013 {
            let target = pb::PrivateChatMsgRecordReq::decode(packet.body.clone())?.target_player_id;
            let stream = Self::stream(scene, peer, 2, target)?;
            let exists =
                sqlx::query_scalar::<_, i32>("SELECT 1 FROM of_native_players WHERE uid=$1")
                    .bind(i64::from(target))
                    .fetch_optional(&self.db)
                    .await?
                    .is_some();
            let status = if exists && target != peer.player.uid {
                1
            } else {
                11
            };
            let mut messages = Vec::new();
            if status == 1 {
                let rows = self.history(stream).await?;
                if let Some((latest, _)) = rows.first() {
                    sqlx::query("UPDATE of_native_chat_contacts SET seen=greatest(seen,$3) WHERE owner_uid=$1 AND peer_uid=$2")
                        .bind(i64::from(peer.player.uid)).bind(i64::from(target)).bind(latest).execute(&self.db).await?;
                }
                messages = rows.into_iter().map(|(_, m)| m).collect();
            }
            peer.send(
                2014,
                packet.packet_id,
                wire(pb::PrivateChatMsgRecordRsp {
                    status,
                    msg_record: messages,
                }),
            )?;
            return Ok(true);
        }
        if packet.msg_id != 1933 {
            return Ok(false);
        }
        let req = pb::SendChatMsgReq::decode(packet.body.clone())?;
        if req.text.starts_with("/collapse") && crate::multiplayer::service()?.collapse_command(&self.db,scene,peer,&req,packet.packet_id).await? {return Ok(true)}
        let reject = |status| {
            peer.send(
                1934,
                packet.packet_id,
                wire(pb::SendChatMsgRsp {
                    status,
                    ..Default::default()
                }),
            )
        };
        let Some(text) = clean(&req.text).filter(|text| req.expression != 0 || !text.is_empty()) else {
            reject(3)?;
            return Ok(true);
        };
        if !(0..=2).contains(&req.r#type) {
            reject(3)?;
            return Ok(true);
        }
        let (rx, ack) = self
            .enqueue(scene, peer, req.r#type, req.player_id, text, req.expression)
            .await?;
        let (status, msg) = rx.await??;
        if status == 1 {
            scene.publish_chat(peer, packet.packet_id, req.r#type, req.player_id, msg)?;
        } else {
            reject(status)?;
        }
        let _ = ack.send(());
        Ok(true)
    }
}
