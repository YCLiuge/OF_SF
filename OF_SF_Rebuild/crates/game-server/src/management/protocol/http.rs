//! Bounded loopback HTTP transport. The parsed head is borrowed from one buffer for the whole request.
use super::{
    request::{self, Request},
    route, Fault, Service, VERSION,
};
use crate::management::{endpoint::Endpoint, panel};
use serde_json::json;
use std::{io, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader},
    time::timeout,
};

const LOGIN_COVER: &str = "/admin/morning_e86a1c543e13.webp";
async fn receive<'a>(
    sock: &mut (impl AsyncRead + Unpin),
    head: &'a mut Vec<u8>,
) -> Result<(Request<'a>, Vec<u8>), Fault> {
    let mut reader = BufReader::new(sock);
    let mut bounded = (&mut reader).take(8192);
    while !head.ends_with(b"\r\n\r\n") {
        if bounded
            .read_until(b'\n', head)
            .await
            .map_err(|_| Fault::bad())?
            == 0
        {
            break;
        }
    }
    let r = request::parse(std::str::from_utf8(head).map_err(|_| Fault::bad())?)?;
    let mut data = vec![0; r.len];
    reader
        .read_exact(&mut data)
        .await
        .map_err(|_| Fault::bad())?;
    Ok((r, data))
}
async fn asset(
    sock: &mut (impl AsyncWrite + Unpin),
    r: &Request<'_>,
    mime: &str,
    bytes: &[u8],
    tag: &str,
) -> io::Result<()> {
    let lifetime = if r.target == LOGIN_COVER {
        "public, max-age=31536000, immutable"
    } else {
        "public, max-age=0, must-revalidate"
    };
    let cache = format!("Cache-Control: {lifetime}\r\nETag: {tag}");
    if r.headers.get("if-none-match").is_some_and(|value| {
        value
            .split(',')
            .map(str::trim)
            .any(|item| item == "*" || item.strip_prefix("W/").unwrap_or(item) == tag)
    }) {
        let head = format!("HTTP/1.1 304 Not Modified\r\n{cache}\r\nConnection: close\r\n\r\n");
        return timeout(Duration::from_secs(3), async {
            sock.write_all(head.as_bytes()).await?;
            sock.shutdown().await
        })
        .await?;
    }
    let head=format!("HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {}\r\n{cache}\r\nConnection: close\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'\r\n\r\n",bytes.len());
    timeout(Duration::from_secs(3), async {
        sock.write_all(head.as_bytes()).await?;
        sock.write_all(bytes).await?;
        sock.shutdown().await
    })
    .await?
}

pub(in crate::management) async fn client(
    mut sock: impl AsyncRead + AsyncWrite + Unpin,
    service: &Service,
    endpoint: &Endpoint,
) -> io::Result<()> {
    let mut head = Vec::new();
    let input = timeout(Duration::from_secs(4), receive(&mut sock, &mut head))
        .await
        .map_err(io::Error::other)?;
    let output = match input {
        Ok((r, data)) => match r
            .headers
            .get("host")
            .ok_or_else(Fault::bad)
            .and_then(|host| endpoint.origin(host))
        {
            Ok(origin) => {
                if r.method == "GET" {
                    if let Some((mime, bytes, tag)) = panel::get(r.target) {
                        return asset(&mut sock, &r, mime, bytes, tag).await;
                    }
                }
                route(&r, &data, service, endpoint, &origin).await
            }
            Err(fault) => Err(fault),
        },
        Err(fault) => Err(fault),
    };
    let mut etag = String::new();
    let mut stop_after_response = false;
    let (code, body, cookie) = match output {
        Ok(r) => {
            stop_after_response = r.stop_after_response;
            if let Some(tag) = r.etag {
                etag = format!("ETag: {tag}\r\n");
            }
            (
                200,
                if r.wrapped {
                    json!({"apiVersion":VERSION,"ok":true,"result":r.value})
                } else {
                    r.value
                },
                r.cookie,
            )
        }
        Err(Fault(code, e)) => (
            code,
            json!({"apiVersion":VERSION,"ok":false,"error":{"code":e,"message":e}}),
            None,
        ),
    };
    let body = serde_json::to_vec(&body)?;
    let cookie = cookie.map_or_else(String::new, |s| format!("Set-Cookie: {s}\r\n"));
    let reason = match code {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        412 => "Precondition Failed",
        413 => "Payload Too Large",
        415 => "Unsupported Media Type",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        _ => "Service Unavailable",
    };
    let header=format!("HTTP/1.1 {code} {reason}\r\nContent-Type: application/json; charset=utf-8\r\nContent-Length: {}\r\n{cookie}{etag}Connection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n\r\n",body.len());
    let written = timeout(Duration::from_secs(3), async {
        sock.write_all(header.as_bytes()).await?;
        sock.write_all(&body).await?;
        sock.shutdown().await
    })
    .await;
    if stop_after_response {
        service.shutdown.notify_one()
    }
    written?
}
