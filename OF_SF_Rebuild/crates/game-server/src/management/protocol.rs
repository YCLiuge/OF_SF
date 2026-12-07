use super::{
    actions,
    identity::{Authority, Principal},
    is_write, operations,
    status::Manager,
    Fault, Page, VERSION,
};
use serde_json::{json, Value};
use sqlx::PgPool;
use std::{collections::BTreeMap, io, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpStream,
    time::timeout,
};

const MAX_BODY: usize = 64 * 1024;
struct Request<'a> {
    method: &'a str,
    target: &'a str,
    headers: BTreeMap<String, &'a str>,
    len: usize,
}
fn parse(raw: &str) -> Result<Request<'_>, Fault> {
    let mut lines = raw
        .strip_suffix("\r\n\r\n")
        .ok_or(Fault::bad())?
        .split("\r\n");
    let mut first = lines.next().ok_or(Fault::bad())?.split(' ');
    let (method, target, ver) = (
        first.next().ok_or(Fault::bad())?,
        first.next().ok_or(Fault::bad())?,
        first.next().ok_or(Fault::bad())?,
    );
    if first.next().is_some() || !matches!(ver, "HTTP/1.0" | "HTTP/1.1") {
        return Err(Fault::bad());
    }
    let mut headers = BTreeMap::new();
    for line in lines {
        let (k, v) = line.split_once(':').ok_or(Fault::bad())?;
        if k.is_empty()
            || !k.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
            || headers.insert(k.to_ascii_lowercase(), v.trim()).is_some()
        {
            return Err(Fault::bad());
        }
    }
    if headers.contains_key("transfer-encoding") {
        return Err(Fault::bad());
    }
    let len = headers
        .get("content-length")
        .map(|n| n.parse().map_err(|_| Fault::bad()))
        .transpose()?
        .unwrap_or(0);
    if len > MAX_BODY {
        return Err(Fault(413, "payload_too_large"));
    }
    if method == "GET" && len != 0 {
        return Err(Fault::bad());
    }
    Ok(Request {
        method,
        target,
        headers,
        len,
    })
}
fn prop(name: &str) -> Value {
    match name {
        "limit" => json!({"type":"integer","minimum":1,"maximum":200}),
        "offset" => json!({"type":"integer","minimum":0,"maximum":1000000}),
        "uid" | "revision" | "expires_at" | "id" | "before" => {
            json!({"type":"integer","minimum":1})
        }
        "enabled" => json!({"type":"boolean"}),
        "images" => json!({"type":"array","maxItems":4,"items":{"type":"string"}}),
        "password_version" => json!({"type":"integer","minimum":0}),
        "new_password" => {
            json!({"type":"string","format":"password","minLength":8,"maxLength":128,"writeOnly":true})
        }
        _ => json!({"type":"string"}),
    }
}
fn spec(name: &str) -> Value {
    if name == "capacity.set" {
        return json!({"type":"object","properties":{"limit":{"type":"integer","minimum":1,"maximum":1000000}},"required":["limit"],"additionalProperties":false});
    }
    if let Some(s) = super::configuration::SCHEMAS.get(name) {
        return s["inputSchema"].clone();
    }
    let (fields, required): (&[&str], &[&str]) = match name {
        "accounts.list" | "realm.online" => (&["query", "limit", "offset"], &[]),
        "gm.list" | "audit.list" | "accounts.bans" => (&["limit"], &[]),
        "accounts.find" => (&["field", "value"], &["field", "value"]),
        "maintenance.list" => (&["before", "limit"], &[]),
        "notice.publish" => (&["title", "body", "images"], &["title", "body"]),
        "notice.edit" => (&["id", "title", "body", "images"], &["id"]),
        "notice.withdraw" => (&["id"], &["id"]),
        "accounts.reset" => (
            &[
                "username",
                "account_ref",
                "password_version",
                "new_password",
            ],
            &[
                "username",
                "account_ref",
                "password_version",
                "new_password",
            ],
        ),
        "accounts.kick" | "accounts.unban" | "accounts.detail" => {
            (&["account_ref"], &["account_ref"])
        }
        "rewards.catalog" => (&["channel", "group", "query", "offset"], &["channel"]),
        "accounts.ban" => (
            &["account_ref", "reason", "expires_at"],
            &["account_ref", "reason"],
        ),
        "gm.grant" | "gm.revoke" => (&["username", "uid"], &[]),
        "maintenance.set" => (&["enabled", "reason", "revision"], &["enabled"]),
        _ => (&[], &[]),
    };
    let mut props = json!({});
    for key in fields {
        props[*key] = prop(key);
    }
    if name == "accounts.find" {
        props["field"] = json!({"type":"string","enum":["username","nickname","uid"]})
    }
    if matches!(name, "accounts.list" | "realm.online" | "maintenance.list") {
        props["limit"]["maximum"] = json!(100)
    }
    let mut schema = json!({"type":"object","required":required,"additionalProperties":false,"properties":props});
    if matches!(name, "gm.grant" | "gm.revoke") {
        schema["minProperties"] = json!(1);
        schema["maxProperties"] = json!(1)
    }
    schema
}
fn schema(user: &Principal) -> Value {
    let mut ops = json!({});
    for (name, desc) in operations().filter(|(n, _)| user.can(n)) {
        ops[name] = json!({"availability":super::configuration::SCHEMAS[name]["availability"].as_str().unwrap_or("running"),"description":desc,"readOnly":!is_write(name),"inputSchema":spec(name)});
    }
    json!({"operations":ops,"maxInputBytes":MAX_BODY})
}
fn openapi(user: &Principal, port: u16) -> Value {
    let mut paths = json!({});
    for (name, desc) in operations().filter(|(n, _)| user.can(n)) {
        let input = spec(name);
        let mut entry = json!({"operationId":name,"summary":desc,"responses":{"200":{"description":"Success"}}});
        let method = if is_write(name) {
            entry["requestBody"] =
                json!({"required":true,"content":{"application/json":{"schema":input}}});
            "post"
        } else {
            entry["parameters"] = json!(input["properties"]
                .as_object()
                .unwrap()
                .iter()
                .map(|(s, v)| json!({"name":s,"in":"query","schema":v}))
                .collect::<Vec<_>>());
            "get"
        };
        paths[format!("/admin/v1/operations/{name}")][method] = entry;
    }
    json!({"openapi":"3.1.0","info":{"title":"OverField native Manager","version":"1.0"},"paths":paths,
        "security":[{"bearerAuth":[]},{"cookieAuth":[]}],"components":{"securitySchemes":{"bearerAuth":{"type":"http","scheme":"bearer"},"cookieAuth":{"type":"apiKey","in":"cookie","name":format!("of_admin_{port}")}}}})
}
fn component(raw: &str) -> Result<String, Fault> {
    let mut out = Vec::new();
    let mut bytes = raw.bytes();
    while let Some(b) = bytes.next() {
        out.push(match b {
            b'+' => b' ',
            b'%' => {
                let hi = (bytes.next().ok_or(Fault::bad())? as char)
                    .to_digit(16)
                    .ok_or(Fault::bad())?;
                let lo = (bytes.next().ok_or(Fault::bad())? as char)
                    .to_digit(16)
                    .ok_or(Fault::bad())?;
                (hi * 16 + lo) as u8
            }
            v => v,
        });
    }
    String::from_utf8(out).map_err(|_| Fault::bad())
}
fn query(op: &str, parts: Option<&str>) -> Result<Value, Fault> {
    let mut v = json!({});
    let specs = spec(op);
    let props = &specs["properties"];
    if let Some(parts) = parts {
        for pair in parts.split('&') {
            let (k, s) = pair.split_once('=').ok_or(Fault::bad())?;
            let k = component(k)?;
            let s = component(s)?;
            if props.get(&k).is_none() || v.get(&k).is_some() || s.contains('\0') {
                return Err(Fault::bad());
            }
            v[&k] = if props[&k]["type"] == "integer" {
                json!(s.parse::<i64>().map_err(|_| Fault::bad())?)
            } else if props[&k]["type"] == "boolean" {
                json!(match s.as_str() {
                    "true" => true,
                    "false" => false,
                    _ => return Err(Fault::bad()),
                })
            } else {
                json!(s)
            };
        }
    }
    Ok(v)
}
pub(super) struct Service {
    pub shutdown: std::sync::Arc<tokio::sync::Notify>,
    pub reader: Manager,
    pub write: PgPool,
    pub identity: Authority,
    pub port: u16,
}
struct Reply {
    value: Value,
    cookie: Option<String>,
    wrapped: bool,
}
impl Reply {
    fn new(value: Value) -> Self {
        Self {
            value,
            cookie: None,
            wrapped: true,
        }
    }
}
async fn route(r: Request<'_>, data: &[u8], s: &Service) -> Result<Reply, Fault> {
    let host = *r.headers.get("host").ok_or(Fault::bad())?;
    if ![
        format!("127.0.0.1:{}", s.port),
        format!("localhost:{}", s.port),
    ]
    .iter()
    .any(|h| host.eq_ignore_ascii_case(h))
    {
        return Err(Fault(400, "invalid_host"));
    }
    let path = r
        .target
        .strip_prefix("/admin/v1/")
        .ok_or(Fault::unknown())?;
    let (path, qs) = path
        .split_once('?')
        .map_or((path, None), |(p, q)| (p, Some(q)));
    let body = if r.method == "POST" {
        if r.headers
            .get("origin")
            .is_some_and(|v| !v.eq_ignore_ascii_case(&format!("http://{host}")))
        {
            return Err(Fault(403, "invalid_origin"));
        }
        if !r.headers.get("content-type").is_some_and(|v| {
            v.split(';')
                .next()
                .unwrap_or("")
                .trim()
                .eq_ignore_ascii_case("application/json")
        }) {
            return Err(Fault(415, "unsupported_media_type"));
        }
        let v: Value = serde_json::from_slice(data).map_err(|_| Fault::bad())?;
        if !v.is_object() {
            return Err(Fault::bad());
        }
        v
    } else {
        json!({})
    };
    let cookie = s.identity.cookie(r.headers.get("cookie").copied(), s.port);
    let set_cookie = |token: &str, age: u32| {
        format!(
            "of_admin_{}={token}; Path=/admin/v1; HttpOnly; SameSite=Strict; Max-Age={age}",
            s.port
        )
    };
    if path == "auth/login" && r.method == "POST" && qs.is_none() {
        let (token, principal) = s.identity.login(&body).await?;
        return Ok(Reply {
            value: principal,
            cookie: Some(set_cookie(&token, 28800)),
            wrapped: true,
        });
    }
    let user = s
        .identity
        .user(r.headers.get("authorization").copied(), cookie)
        .await?;
    if !path.starts_with("operations/") {
        if qs.is_some() {
            return Err(Fault::bad());
        }
        if path.starts_with("operators") && !user.root {
            return Err(Fault(403, "forbidden"));
        }
        return match (r.method, path) {
            ("GET", "schema") => Ok(Reply::new(schema(&user))),
            ("GET", "openapi.json") => Ok(Reply {
                value: openapi(&user, s.port),
                cookie: None,
                wrapped: false,
            }),
            ("GET", "auth/session") => Ok(Reply::new(user.public())),
            ("POST", "auth/logout") => {
                actions::only(&body, &[])?;
                s.identity.logout(cookie).await?;
                Ok(Reply {
                    value: json!({"logged_out":true}),
                    cookie: Some(set_cookie("", 0)),
                    wrapped: true,
                })
            }
            ("GET", "operators") => Ok(Reply::new(s.identity.operators().await?)),
            ("POST", "operators" | "operators/permissions") => Ok(Reply::new(
                s.identity
                    .edit(&user.name, path == "operators", &body)
                    .await?,
            )),
            _ => Err(Fault::unknown()),
        };
    }
    let op = &path["operations/".len()..];
    if !operations().any(|(n, _)| n == op) {
        return Err(Fault::unknown());
    }
    if !user.can(op) {
        return Err(Fault(403, "forbidden"));
    }
    if r.method != if is_write(op) { "POST" } else { "GET" } {
        return Err(Fault(405, "invalid_method"));
    }
    if super::offline::contains(op) {
        return Err(Fault(409, "requires_stopped_realm_cli"));
    }
    let value = if is_write(op) {
        if !user.root
            && matches!(op, "notice.publish" | "notice.edit")
            && body
                .get("images")
                .and_then(Value::as_array)
                .is_some_and(|list| !list.is_empty())
        {
            return Err(Fault(403, "forbidden"));
        }
        if qs.is_some() {
            return Err(Fault::bad());
        }
        let expected = r.headers.get("if-match").copied();
        if expected.is_some_and(|t| {
            !matches!(
                op,
                "gacha.set"
                    | "events.set"
                    | "rules.schedule"
                    | "plaza.set"
                    | "blessings.set"
                    | "fireworks.set"
                    | "resources.set"
            ) || t.len() != 66
                || !t.starts_with('"')
                || !t.ends_with('"')
                || !t.as_bytes()[1..65]
                    .iter()
                    .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(c))
        }) {
            return Err(Fault::bad());
        }
        if op == "rules.schedule" {
            let mut tx = s.write.begin().await?;
            let result = super::rules::change(&mut tx, &user.name, op, &body, expected).await?;
            tx.commit().await?;
            result
        } else if super::configuration::WRITES
            .iter()
            .any(|(name, _)| *name == op)
        {
            super::configuration::write(&s.write, &user.name, op, &body, expected).await?
        } else {
            if op == "capacity.set" {
                s.reader.resize(&s.write, &user.name, &body).await?
            } else if op == "update-warning" {
                if !user.root {
                    return Err(Fault(403, "forbidden"));
                }
                s.reader.warn_update(&s.write, &user.name, &body).await?
            } else {
                actions::write(&s.write, &user.name, op, &body).await?
            }
        }
    } else {
        let v = query(op, qs)?;
        if super::configuration::READS
            .iter()
            .any(|(name, _)| *name == op)
        {
            super::configuration::read(&s.reader.db, op, &v).await?
        } else if actions::READS.iter().any(|(name, _)| *name == op) {
            actions::read(&s.reader.db, op, &v).await?
        } else {
            let page = Page {
                query: v["query"].as_str().unwrap_or("").trim().to_owned(),
                limit: v["limit"].as_i64().unwrap_or(40),
                offset: v["offset"].as_i64().unwrap_or(0),
            };
            if page.query.chars().count() > 128
                || !(1..=100).contains(&page.limit)
                || !(0..=1_000_000).contains(&page.offset)
            {
                return Err(Fault::bad());
            }
            s.reader
                .run(op, page)
                .await
                .map_err(|_| Fault(503, "storage_error"))?
        }
    };
    Ok(Reply::new(value))
}
pub(super) async fn client(mut sock: TcpStream, service: &Service) -> io::Result<()> {
    let input = timeout(Duration::from_secs(4), async {
        let mut reader = BufReader::new(&mut sock);
        let mut bounded = (&mut reader).take(8192);
        let mut header = Vec::new();
        while !header.ends_with(b"\r\n\r\n") {
            if bounded
                .read_until(b'\n', &mut header)
                .await
                .map_err(|_| Fault::bad())?
                == 0
            {
                break;
            }
        }
        let raw = String::from_utf8(header).map_err(|_| Fault::bad())?;
        let mut data = vec![0; parse(&raw)?.len];
        reader
            .read_exact(&mut data)
            .await
            .map_err(|_| Fault::bad())?;
        Ok::<_, Fault>((raw, data))
    })
    .await
    .map_err(io::Error::other)?;
    if let Ok((raw, _)) = &input {
        if let Ok(r) = parse(raw) {
            let local = r.headers.get("host").is_some_and(|h| {
                h.eq_ignore_ascii_case(&format!("localhost:{}", service.port))
                    || h.eq_ignore_ascii_case(&format!("127.0.0.1:{}", service.port))
            });
            if local && r.method == "GET" {
                if let Some((mime, bytes)) = super::panel::get(r.target) {
                    let head=format!("HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'\r\n\r\n",bytes.len());
                    return timeout(Duration::from_secs(3), async {
                        sock.write_all(head.as_bytes()).await?;
                        sock.write_all(bytes).await
                    })
                    .await?;
                }
            }
        }
    }
    let mut stop_after_response = false;
    let mut etag = String::new();
    let output = match input {
        Ok((raw, data)) => match parse(&raw) {
            Ok(r) => {
                let stopping = r.method == "POST" && r.target == "/admin/v1/operations/realm.stop";
                let versioned = r.method == "GET"
                    && matches!(
                        r.target,
                        "/admin/v1/operations/gacha.get"
                            | "/admin/v1/operations/events.get"
                            | "/admin/v1/operations/rules.get"
                            | "/admin/v1/operations/plaza.get"
                            | "/admin/v1/operations/blessings.get"
                            | "/admin/v1/operations/fireworks.get"
                            | "/admin/v1/operations/resources.get"
                    );
                let result = route(r, &data, service).await;
                if versioned {
                    if let Ok(reply) = &result {
                        etag =
                            format!("ETag: {}\r\n", super::configuration::revision(&reply.value));
                    }
                }
                stop_after_response = stopping && result.is_ok();
                result
            }
            Err(f) => Err(f),
        },
        Err(f) => Err(f),
    };
    let (code, body, cookie) = match output {
        Ok(r) => (
            200,
            if r.wrapped {
                json!({"apiVersion":VERSION,"ok":true,"result":r.value})
            } else {
                r.value
            },
            r.cookie,
        ),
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
        413 => "Payload Too Large",
        415 => "Unsupported Media Type",
        429 => "Too Many Requests",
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
