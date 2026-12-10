use crate::bridge::Bridge;
use anyhow::{ensure, Context, Result};
use base64::{engine::general_purpose::STANDARD, Engine};
use of_mod_protocol::{extension as ipc, player};
use player::{
    client_message::Body as Command, reply::Result as Reply, server_message::Body as Response,
};
use prost::Message;
use std::{collections::HashMap, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    net::TcpStream,
    sync::{mpsc, watch},
    time::{interval_at, timeout, Instant},
};

const SESSION_PATH: &str = "/mod/v1/session";
const PROTOCOL: &str = "ofsf.mod.player.v1";
const LIMIT: usize = 16 * 1024;
const HANDSHAKE: Duration = Duration::from_secs(10);
const WRITE_TIMEOUT: Duration = Duration::from_secs(5);
const PING_INTERVAL: Duration = Duration::from_secs(20);

pub async fn session(
    socket: TcpStream,
    bridge: Bridge,
    mut stop: watch::Receiver<bool>,
) -> Result<()> {
    socket.set_nodelay(true)?;
    let (read, mut write) = socket.into_split();
    let mut read = BufReader::new(read);
    let key = timeout(HANDSHAKE, handshake(&mut read)).await??;
    let key = format!("{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11");
    let accept = STANDARD.encode(ring::digest::digest(
        &ring::digest::SHA1_FOR_LEGACY_USE_ONLY,
        key.as_bytes(),
    ));
    let upgrade = format!("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\nSec-WebSocket-Protocol: {PROTOCOL}\r\n\r\n");
    timeout(WRITE_TIMEOUT, write.write_all(upgrade.as_bytes())).await??;

    let (incoming, mut frames) = mpsc::channel(4);
    let reader = tokio::spawn(async move {
        while let Ok(frame) = read_frame(&mut read).await {
            if incoming.try_send(frame).is_err() {
                break;
            }
        }
    });
    let _reader = Reader(reader);

    let mut requests = Requests::default();
    let Some(client) = timeout(HANDSHAKE, requests.next(&mut frames, &mut write)).await?? else {
        return Ok(());
    };
    let Some(Command::Bind(bind)) = client.body else {
        reply(
            &mut write,
            client.request_id,
            failure(player::ErrorCode::BindRequired),
        )
        .await?;
        return send_frame(&mut write, 8, &1008u16.to_be_bytes()).await;
    };
    if bind.ticket.len() != 32 {
        reply(
            &mut write,
            client.request_id,
            failure(player::ErrorCode::InvalidArgument),
        )
        .await?;
        return send_frame(&mut write, 8, &1008u16.to_be_bytes()).await;
    }
    let Ok((result, mut updates)) = bridge.bind(bind.ticket).await else {
        reply(
            &mut write,
            client.request_id,
            failure(player::ErrorCode::Unavailable),
        )
        .await?;
        return send_frame(&mut write, 8, &1013u16.to_be_bytes()).await;
    };
    let binding = match result {
        ipc::reply::Result::RoleBinding(binding) => binding,
        ipc::reply::Result::Failure(reason) => {
            reply(
                &mut write,
                client.request_id,
                Reply::Failure(map_error(reason)),
            )
            .await?;
            return send_frame(&mut write, 8, &1008u16.to_be_bytes()).await;
        }
        _ => {
            reply(
                &mut write,
                client.request_id,
                failure(player::ErrorCode::Unavailable),
            )
            .await?;
            return send_frame(&mut write, 8, &1011u16.to_be_bytes()).await;
        }
    };
    reply(
        &mut write,
        client.request_id,
        Reply::Bound(scopes(binding.public_chat_send_scopes)),
    )
    .await?;

    let mut heartbeat = interval_at(Instant::now() + PING_INTERVAL, PING_INTERVAL);
    loop {
        tokio::select! {
            _ = stop.changed() => {
                return invalidate(&mut write, error(player::ErrorCode::Draining)).await;
            }
            changed = updates.changed() => {
                if changed.is_err() {
                    return invalidate(&mut write, error(player::ErrorCode::Unavailable)).await;
                }
                let update = updates.borrow_and_update().clone();
                if let Some(update) = update {
                    if let Some(ended) = update.ended {
                        return invalidate(&mut write, map_error(ended)).await;
                    }
                    response(&mut write, Response::ScopesChanged(scopes(update.public_chat_send_scopes))).await?;
                }
            }
            _ = heartbeat.tick() => {
                if requests.awaiting_pong {
                    return send_frame(&mut write, 8, &1001u16.to_be_bytes()).await;
                }
                send_frame(&mut write, 9, b"ofsf").await?;
                requests.awaiting_pong = true;
            }
            frame = frames.recv() => {
                let Some(frame) = frame else {
                    return send_frame(&mut write, 8, &1002u16.to_be_bytes()).await;
                };
                match requests.input(frame, &mut write).await? {
                    Input::Continue => (),
                    Input::Closed => return Ok(()),
                    Input::Command(cmd) => {
                        let result = match cmd.body {
                            Some(Command::SendPublicChat(send)) => player_chat(&bridge, binding.binding_id, send).await,
                            _ => failure(player::ErrorCode::InvalidArgument),
                        };
                        reply(&mut write, cmd.request_id, result).await?;
                    }
                }
            }
        }
    }
}

async fn player_chat(bridge: &Bridge, binding_id: u64, send: player::SendPublicChat) -> Reply {
    let Some(scope) = send.expected_scope else {
        return failure(player::ErrorCode::InvalidArgument);
    };
    if send.command_id.len() != 16
        || send.command_id[6] >> 4 != 7
        || send.command_id[8] >> 6 != 2
        || !matches!(scope.kind, 1 | 2)
        || scope.access_generation == 0
        || send.text.len() > LIMIT / 2
    {
        return failure(player::ErrorCode::InvalidArgument);
    }
    let id = send.command_id;
    let wire = ipc::SendPublicChat {
        binding_id,
        expected_stream: Some(ipc::PublicChatStream {
            kind: scope.kind,
            channel_id: scope.channel_id,
        }),
        expected_access_generation: scope.access_generation,
        command_id: id.clone(),
        text: send.text,
    };
    match bridge.send(wire).await {
        Ok(ipc::reply::Result::ChatReceipt(receipt)) => Reply::ChatReceipt(player::ChatReceipt {
            command_id: id,
            message_id: receipt.message_id,
        }),
        Ok(ipc::reply::Result::Failure(reason)) => Reply::Failure(map_error(reason)),
        _ => failure(player::ErrorCode::Unavailable),
    }
}

fn scopes(scopes: Vec<ipc::PublicChatSendScope>) -> player::PublicChatScopes {
    player::PublicChatScopes {
        scopes: scopes
            .into_iter()
            .filter_map(|scope| {
                let stream = scope.stream?;
                Some(player::PublicChatScope {
                    kind: stream.kind,
                    channel_id: stream.channel_id,
                    access_generation: scope.access_generation,
                })
            })
            .collect(),
    }
}

fn map_error(reason: ipc::Failure) -> player::Failure {
    use ipc::ErrorCode as Game;
    use player::ErrorCode as Ws;
    let code = match Game::try_from(reason.code) {
        Ok(Game::InvalidArgument) => Ws::InvalidArgument,
        Ok(Game::PermissionDenied) => Ws::PermissionDenied,
        Ok(Game::BindRequired) => Ws::BindRequired,
        Ok(Game::ScopeChanged) => Ws::ScopeChanged,
        Ok(Game::Overloaded | Game::StreamLimit) => Ws::Overloaded,
        Ok(Game::CommandExpired) => Ws::CommandExpired,
        Ok(Game::CommandConflict) => Ws::CommandConflict,
        Ok(Game::ChatRejected) => Ws::ChatRejected,
        Ok(Game::Draining) => Ws::Draining,
        _ => Ws::Unavailable,
    };
    player::Failure {
        code: code as i32,
        retry_after_ms: reason.retry_after_ms,
        native_chat_status: reason.native_chat_status,
    }
}

fn error(code: player::ErrorCode) -> player::Failure {
    player::Failure {
        code: code as i32,
        retry_after_ms: 0,
        native_chat_status: None,
    }
}

fn failure(code: player::ErrorCode) -> Reply {
    Reply::Failure(error(code))
}

async fn invalidate(write: &mut (impl AsyncWrite + Unpin), reason: player::Failure) -> Result<()> {
    response(
        write,
        Response::BindingInvalidated(player::BindingInvalidated {
            reason: Some(reason),
        }),
    )
    .await?;
    send_frame(write, 8, &1008u16.to_be_bytes()).await
}

async fn reply(
    write: &mut (impl AsyncWrite + Unpin),
    request_id: u64,
    result: Reply,
) -> Result<()> {
    response(
        write,
        Response::Reply(player::Reply {
            request_id,
            result: Some(result),
        }),
    )
    .await
}

async fn response(write: &mut (impl AsyncWrite + Unpin), body: Response) -> Result<()> {
    let bytes = player::ServerMessage { body: Some(body) }.encode_to_vec();
    send_frame(write, 2, &bytes).await
}

struct Reader(tokio::task::JoinHandle<()>);

impl Drop for Reader {
    fn drop(&mut self) {
        self.0.abort();
    }
}

async fn handshake(read: &mut (impl tokio::io::AsyncBufRead + Unpin)) -> Result<String> {
    let mut bytes = Vec::new();
    loop {
        let chunk = read.fill_buf().await?;
        ensure!(!chunk.is_empty(), "incomplete WebSocket upgrade");
        let take = chunk
            .iter()
            .position(|byte| *byte == b'\n')
            .map_or(chunk.len(), |pos| pos + 1);
        ensure!(
            bytes.len() + take <= 8192,
            "WebSocket upgrade exceeds header limit"
        );
        bytes.extend_from_slice(&chunk[..take]);
        read.consume(take);
        if bytes.ends_with(b"\r\n\r\n") {
            break;
        }
    }
    let mut lines = std::str::from_utf8(&bytes)?.split("\r\n");
    ensure!(
        lines.next() == Some(&format!("GET {SESSION_PATH} HTTP/1.1")),
        "invalid WebSocket request"
    );
    let mut headers = HashMap::new();
    for line in lines.take_while(|line| !line.is_empty()) {
        let (key, value) = line.split_once(':').context("invalid WebSocket header")?;
        ensure!(
            !key.is_empty() && key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-'),
            "invalid WebSocket header name"
        );
        ensure!(
            headers
                .insert(key.to_ascii_lowercase(), value.trim())
                .is_none(),
            "duplicate WebSocket header"
        );
    }
    ensure!(
        !headers.contains_key("origin")
            && !headers.contains_key("transfer-encoding")
            && headers
                .get("content-length")
                .is_none_or(|value| *value == "0"),
        "unexpected WebSocket origin or body"
    );
    ensure!(
        headers.get("host").is_some_and(|host| !host.is_empty())
            && to_token(&headers, "connection", "upgrade")
            && to_token(&headers, "upgrade", "websocket")
            && headers.get("sec-websocket-version") == Some(&"13")
            && headers
                .get("sec-websocket-protocol")
                .is_some_and(|value| value.split(',').any(|p| p.trim() == PROTOCOL)),
        "missing WebSocket upgrade or subprotocol"
    );
    let key = *headers
        .get("sec-websocket-key")
        .context("missing WebSocket key")?;
    ensure!(STANDARD.decode(key)?.len() == 16, "invalid WebSocket key");
    Ok(key.into())
}

fn to_token(map: &HashMap<String, &str>, field: &str, token: &str) -> bool {
    map.get(field).is_some_and(|value| {
        value
            .split(',')
            .any(|part| part.trim().eq_ignore_ascii_case(token))
    })
}

struct Frame {
    fin: bool,
    kind: u8,
    payload: Vec<u8>,
}

async fn read_frame(read: &mut (impl AsyncRead + Unpin)) -> Result<Frame> {
    let first = read.read_u8().await?;
    let second = read.read_u8().await?;
    let fin = first & 0x80 != 0;
    let kind = first & 0x0f;
    ensure!(
        first & 0x70 == 0 && second & 0x80 != 0 && matches!(kind, 0 | 2 | 8 | 9 | 10),
        "invalid WebSocket frame"
    );
    let short = second & 0x7f;
    ensure!(
        kind < 8 || (fin && short <= 125),
        "invalid WebSocket control frame"
    );
    let size = match short {
        126 => {
            let size = read.read_u16().await? as usize;
            ensure!(size >= 126, "non-canonical WebSocket frame length");
            size
        }
        127 => anyhow::bail!("WebSocket frame exceeds size limit"),
        size => size as usize,
    };
    ensure!(size <= LIMIT, "WebSocket frame exceeds size limit");
    let mut mask = [0; 4];
    read.read_exact(&mut mask).await?;
    let mut payload = vec![0; size];
    read.read_exact(&mut payload).await?;
    for (i, byte) in payload.iter_mut().enumerate() {
        *byte ^= mask[i % 4];
    }
    Ok(Frame { fin, kind, payload })
}

async fn send_frame(write: &mut (impl AsyncWrite + Unpin), kind: u8, bytes: &[u8]) -> Result<()> {
    ensure!(
        bytes.len() <= LIMIT,
        "WebSocket response exceeds size limit"
    );
    timeout(WRITE_TIMEOUT, async {
        write.write_u8(0x80 | kind).await?;
        if bytes.len() <= 125 {
            write.write_u8(bytes.len() as u8).await?;
        } else {
            write.write_u8(126).await?;
            write.write_u16(bytes.len() as u16).await?;
        }
        write.write_all(bytes).await
    })
    .await??;
    Ok(())
}

#[derive(Default)]
struct Requests {
    last_id: u64,
    awaiting_pong: bool,
    partial: Option<(Vec<u8>, u8)>,
}

enum Input {
    Continue,
    Closed,
    Command(player::ClientMessage),
}

impl Requests {
    async fn next(
        &mut self,
        frames: &mut mpsc::Receiver<Frame>,
        write: &mut (impl AsyncWrite + Unpin),
    ) -> Result<Option<player::ClientMessage>> {
        loop {
            let frame = frames
                .recv()
                .await
                .context("WebSocket closed before binding")?;
            match self.input(frame, write).await? {
                Input::Continue => (),
                Input::Closed => return Ok(None),
                Input::Command(cmd) => return Ok(Some(cmd)),
            }
        }
    }

    async fn input(
        &mut self,
        frame: Frame,
        write: &mut (impl AsyncWrite + Unpin),
    ) -> Result<Input> {
        let bytes = match frame.kind {
            0 => {
                let (pending, count) = self
                    .partial
                    .as_mut()
                    .context("unexpected WebSocket continuation")?;
                ensure!(
                    pending.len() + frame.payload.len() <= LIMIT && *count < 16,
                    "fragmented WebSocket message exceeds limit"
                );
                pending.extend_from_slice(&frame.payload);
                *count += 1;
                if !frame.fin {
                    return Ok(Input::Continue);
                }
                self.partial
                    .take()
                    .expect("continuation requires a partial message")
                    .0
            }
            2 => {
                ensure!(
                    self.partial.is_none(),
                    "new WebSocket message before final continuation"
                );
                if !frame.fin {
                    self.partial = Some((frame.payload, 1));
                    return Ok(Input::Continue);
                }
                frame.payload
            }
            8 => {
                ensure!(frame.payload.len() != 1, "invalid WebSocket close");
                send_frame(write, 8, &frame.payload).await?;
                return Ok(Input::Closed);
            }
            9 => {
                send_frame(write, 10, &frame.payload).await?;
                return Ok(Input::Continue);
            }
            10 => {
                if frame.payload == b"ofsf" {
                    self.awaiting_pong = false;
                }
                return Ok(Input::Continue);
            }
            _ => unreachable!("validated WebSocket opcode"),
        };
        let cmd = player::ClientMessage::decode(bytes.as_slice())?;
        ensure!(
            cmd.request_id > self.last_id,
            "WebSocket request IDs must increase"
        );
        self.last_id = cmd.request_id;
        Ok(Input::Command(cmd))
    }
}

#[cfg(all(test, windows))]
mod tests;
