use super::*;
use crate::bridge::{Bridge, Config, ImagePin};
use ipc::{client_frame::Body, reply::Result as IpcReply, server_frame::Body as IpcResponse};
use sha2::{Digest, Sha256};
use tokio::net::{windows::named_pipe::ServerOptions, TcpListener};

async fn read_request(socket: &mut (impl AsyncRead + Unpin)) -> ipc::ClientFrame {
    let mut bytes = vec![0; socket.read_u32().await.unwrap() as usize];
    socket.read_exact(&mut bytes).await.unwrap();
    ipc::ClientFrame::decode(bytes.as_slice()).unwrap()
}

async fn pipe_response(socket: &mut (impl AsyncWrite + Unpin), body: IpcResponse) {
    let bytes = ipc::ServerFrame { body: Some(body) }.encode_to_vec();
    socket.write_u32(bytes.len() as u32).await.unwrap();
    socket.write_all(&bytes).await.unwrap();
}

async fn pipe_reply(socket: &mut (impl AsyncWrite + Unpin), request_id: u64, result: IpcReply) {
    pipe_response(
        socket,
        IpcResponse::Reply(ipc::Reply {
            request_id,
            result: Some(result),
        }),
    )
    .await;
}

async fn send_masked(socket: &mut TcpStream, kind: u8, fin: bool, input: &[u8]) {
    assert!(input.len() <= 125);
    let first = kind | if fin { 0x80 } else { 0 };
    let mask = [13, 57, 99, 17];
    let mut bytes = vec![first, 0x80 | input.len() as u8];
    bytes.extend_from_slice(&mask);
    bytes.extend(input.iter().enumerate().map(|(i, byte)| byte ^ mask[i % 4]));
    socket.write_all(&bytes).await.unwrap();
}

async fn read_player(socket: &mut (impl AsyncRead + Unpin)) -> Response {
    assert_eq!(socket.read_u8().await.unwrap(), 0x82);
    let length = socket.read_u8().await.unwrap();
    let length = if length == 126 {
        socket.read_u16().await.unwrap() as usize
    } else {
        length as usize
    };
    let mut bytes = vec![0; length];
    socket.read_exact(&mut bytes).await.unwrap();
    player::ServerMessage::decode(bytes.as_slice())
        .unwrap()
        .body
        .unwrap()
}

fn identity() -> String {
    let output = std::process::Command::new("whoami")
        .args(["/user", "/fo", "csv", "/nh"])
        .output()
        .unwrap();
    assert!(output.status.success());
    String::from_utf8_lossy(&output.stdout)
        .trim()
        .split(',')
        .next_back()
        .unwrap()
        .trim_matches('"')
        .to_owned()
}

#[tokio::test(flavor = "multi_thread")]
async fn websocket_binding_and_receipt_with_real_windows_pipe() {
    timeout(Duration::from_secs(15), async {
        let pipe = format!(r"\\.\pipe\ofsf-mod-test-{}-{:016x}", std::process::id(), rand::random::<u64>());
        let mut server = ServerOptions::new().first_pipe_instance(true).reject_remote_clients(true).create(&pipe).unwrap();
        let expected = ipc::PublicChatSendScope {
            stream: Some(ipc::PublicChatStream { kind: 1, channel_id: 4 }),
            access_generation: 9,
        };
        let command_id = vec![0x77, 1, 2, 3, 4, 5, 0x71, 7, 0x89, 9, 10, 11, 12, 13, 14, 15];
        let want = command_id.clone();
        let (scope_seen, scope_ack) = tokio::sync::oneshot::channel();
        let game = tokio::spawn(async move {
            server.connect().await.unwrap();
            let req = read_request(&mut server).await;
            assert!(matches!(req.body, Some(Body::Hello(ipc::Hello { major_version: 1, expected_realm_id })) if expected_realm_id == "realm"));
            pipe_reply(&mut server, req.request_id, IpcReply::Welcome(ipc::Welcome {
                major_version: 1, realm_id: "realm".into(), module_id: "module".into(),
                allowed: vec![ipc::Capability::RoleBind as i32, ipc::Capability::ChatPublicSend as i32],
            })).await;
            let req = read_request(&mut server).await;
            assert!(matches!(req.body, Some(Body::BindRole(ipc::BindRole { ticket })) if ticket == vec![0xab; 32]));
            pipe_reply(&mut server, req.request_id, IpcReply::RoleBinding(ipc::RoleBinding {
                binding_id: 42, role_uid: 99, allowed: vec![ipc::Capability::ChatPublicSend as i32],
                public_chat_send_scopes: vec![expected],
            })).await;
            let req = read_request(&mut server).await;
            let Some(Body::SendPublicChat(send)) = req.body else { panic!("expected IPC chat"); };
            assert_eq!(send.binding_id, 42);
            assert_eq!(send.expected_stream, expected.stream);
            assert_eq!(send.expected_access_generation, 9);
            assert_eq!(send.command_id, want);
            assert_eq!(send.text, "普通文本");
            pipe_reply(&mut server, req.request_id, IpcReply::ChatReceipt(ipc::ChatReceipt {
                stream: expected.stream,
                message_id: 501,
            })).await;
            pipe_response(&mut server, IpcResponse::BindingScopeUpdate(ipc::BindingScopeUpdate {
                binding_id: 42, public_chat_send_scopes: vec![], ended: None,
            })).await;
            scope_ack.await.unwrap();
            pipe_response(&mut server, IpcResponse::BindingScopeUpdate(ipc::BindingScopeUpdate {
                binding_id: 42, public_chat_send_scopes: vec![],
                ended: Some(ipc::Failure { code: ipc::ErrorCode::PermissionDenied as i32, retry_after_ms: 0, native_chat_status: None }),
            })).await;
        });
        let path = std::env::current_exe().unwrap();
        let digest = Sha256::digest(std::fs::read(&path).unwrap()).into();
        let bridge = Bridge::spawn(Config {
            pipe, realm: "realm".into(), module: "module".into(), game_sid: identity(),
            game_image: Some(ImagePin { path, digest }),
        }).unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let (_stop, cancelled) = watch::channel(false);
        let service = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            session(socket, bridge, cancelled).await.unwrap();
        });

        let mut ws = BufReader::new(TcpStream::connect(addr).await.unwrap());
        let headers = format!("GET /mod/v1/session HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Protocol: {PROTOCOL}\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n");
        ws.get_mut().write_all(headers.as_bytes()).await.unwrap();
        let mut reply_headers = String::new();
        loop {
            let size = ws.read_line(&mut reply_headers).await.unwrap();
            assert!(size > 0);
            if reply_headers.ends_with("\r\n\r\n") { break; }
        }
        assert!(reply_headers.contains("101 Switching Protocols"));
        assert!(reply_headers.contains("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo="));

        let bind = player::ClientMessage {
            request_id: 1, body: Some(Command::Bind(player::Bind { ticket: vec![0xab; 32] })),
        }.encode_to_vec();
        send_masked(ws.get_mut(), 2, false, &bind[..5]).await;
        send_masked(ws.get_mut(), 0, true, &bind[5..]).await;
        let Response::Reply(player::Reply { request_id: 1, result: Some(Reply::Bound(bound)) }) = read_player(&mut ws).await else { panic!("expected binding"); };
        assert_eq!(bound.scopes.len(), 1);
        let request = player::ClientMessage {
            request_id: 2, body: Some(Command::SendPublicChat(player::SendPublicChat {
                expected_scope: bound.scopes.into_iter().next(), command_id: command_id.clone(), text: "普通文本".into(),
            })),
        }.encode_to_vec();
        send_masked(ws.get_mut(), 2, true, &request).await;
        let Response::Reply(player::Reply { request_id: 2, result: Some(Reply::ChatReceipt(receipt)) }) = read_player(&mut ws).await else { panic!("expected committed receipt"); };
        assert_eq!(receipt.command_id, command_id);
        assert_eq!(receipt.message_id, 501);
        assert!(matches!(read_player(&mut ws).await, Response::ScopesChanged(scopes) if scopes.scopes.is_empty()));
        scope_seen.send(()).unwrap();
        assert!(matches!(read_player(&mut ws).await, Response::BindingInvalidated(end)
            if end.reason.unwrap().code == player::ErrorCode::PermissionDenied as i32));
        assert_eq!(ws.read_u8().await.unwrap(), 0x88);
        service.await.unwrap();
        game.await.unwrap();
    }).await.unwrap();
}
