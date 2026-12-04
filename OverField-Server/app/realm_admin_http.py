"""Opt-in loopback transport for the existing operator API."""
from contextlib import contextmanager
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie, CookieError
import json
import os
import re
import socket
import sqlite3
import threading
from urllib.parse import parse_qsl

from config_revision import revision
import realm_admin as admin
from realm_admin_accounts import Operators, AccessError, SESSION_SECONDS

PREFIX = "/admin/v1"
OPERATIONS = PREFIX + "/operations/"
READ_CONFIG = {name + ".get" for name in ("events", "blessings", "plaza", "fireworks", "gacha", "rules", "resources")}
WRITE_CONFIG = {"events.set", "blessings.set", "plaza.set", "fireworks.set", "gacha.set", "rules.schedule", "resources.set"}
STATUS = {"config_changed": 412, "invalid_request": 400, "unknown_operation": 404, "not_found": 404,
          "already_exists": 409, "state_busy": 409, "storage_error": 500}


def configuration(game_ports, environ=os.environ, *, owner_panel=False):
    raw = environ.get("OF_ADMIN_PORT", "18882" if owner_panel else None)
    if raw in (None, "0"):
        return None
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535 or int(raw) in game_ports:
        raise ValueError("Use OF_ADMIN_PORT=0 to disable the Manager, or select a separate port in 1..65535.")
    token = environ.get("OF_ADMIN_TOKEN")
    if token is not None and not re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", token):
        raise ValueError("Set OF_ADMIN_TOKEN to a separate random 32..256 character URL-safe token.")
    return int(raw), ("Bearer " + token).encode("ascii") if token else None


def authorize_operation(name, spec, data):
    if spec["availability"] == "stopped":
        raise admin.StateBusy("Stop the server and run this operation using the local CLI.")
    if name in ("notice.publish", "notice.edit"):
        paths = data.get("images", [])
    elif name in ("release.publish", "resources.import"):
        paths = [data["file"]]
    else:
        return
    for path in paths:
        if path.replace("\\", "/").startswith("//") or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", path):
            raise ValueError("Supply a local file path for publication.")


def openapi(allowed=None, *, core=True, cookie_name="of_admin_session"):
    obj = {"type": "object"}
    result = {"type": "object", "required": ["apiVersion", "ok", "result"],
              "properties": {"apiVersion": {"const": admin.VERSION}, "ok": {"const": True}, "result": obj}}
    failure = {"type": "object", "required": ["apiVersion", "ok", "error"],
               "properties": {"apiVersion": {"const": admin.VERSION}, "ok": {"const": False},
                              "error": {"type": "object", "required": ["code", "message"],
                                        "properties": {"code": {"type": "string"}, "message": {"type": "string"}}}}}

    def responses(output):
        return {"200": {"description": "Success", "content": {"application/json": {"schema": output}}},
                "default": {"description": "Request failed", "content": {"application/json": {"schema": failure}}}}

    paths = {PREFIX + "/openapi.json": {"get": {"operationId": "getOpenAPI", "responses": responses(obj)}},
             PREFIX + "/schema": {"get": {"operationId": "getAdminSchema", "responses": responses(result)}}}
    auth_routes = [("/auth/login", "post", "login"), ("/auth/session", "get", "session"),
                   ("/auth/logout", "post", "logout")]
    if core:
        auth_routes.extend([("/operators", "get", "listOperators"),
                            ("/operators/permissions", "post", "setOperatorPermissions")])
    for route, method, identifier in auth_routes:
        entry = {"operationId": identifier, "responses": responses(result)}
        if route == "/auth/login":
            entry["security"] = []
            body = {"type": "object", "required": ["username","password"],
                    "properties": {"username":{"type":"string"}, "password":{"type":"string","format":"password","writeOnly":True}}}
        elif route == "/operators/permissions":
            body = {"type":"object", "required":["username","operations","revision"],
                    "properties":{"username":{"type":"string"},
                                  "operations":{"type":"array","items":{"type":"string"}}, "revision":{"type":"integer"}}}
        else:
            body = {"type":"object","maxProperties":0}
        if method == "post":
            entry["requestBody"] = {"required": True, "content": {"application/json":{"schema":body}}}
        paths[PREFIX + route] = {method:entry}
    for name, spec in admin.OPERATIONS.items():
        if allowed is not None and name not in allowed:
            continue
        method = "get" if spec["readOnly"] else "post"
        operation = {"operationId": name, "summary": spec["description"], "responses": responses(result),
                     "x-realm-availability": spec["availability"]}
        if method == "post":
            operation["requestBody"] = {"required": True, "content": {
                "application/json": {"schema": spec["inputSchema"]}}}
        elif spec["inputSchema"]["properties"]:
            inputs = spec["inputSchema"]
            operation["parameters"] = [{"name": key, "in": "query", "required": key in inputs["required"],
                                        "schema": prop} for key,prop in inputs["properties"].items()]
        if name in READ_CONFIG:
            operation["responses"]["200"]["headers"] = {"ETag": {"schema":{"type":"string"},
                "description":"Current configuration revision, for conditional writes."}}
        if name in WRITE_CONFIG:
            operation["parameters"] = [{"name":"If-Match","in":"header","required":False,"schema":{"type":"string"},
                "description":"The ETag from the corresponding GET; a stale revision returns HTTP 412."}]
            operation["responses"]["412"] = operation["responses"]["default"]
        paths[OPERATIONS + name] = {method: operation}
    return {"openapi": "3.1.0", "info": {"title": "OF_SF operator API", "version": "1.0"},
            "security": [{"ownerToken": []}, {"operatorSession": []}], "components": {"securitySchemes": {
                "ownerToken": {"type": "http", "scheme": "bearer"},
                "operatorSession": {"type":"apiKey", "in":"cookie", "name":cookie_name}}}, "paths": paths}


class AdminServer(ThreadingHTTPServer):
    daemon_threads = False  # Finish an owner's write before releasing the realm's lock.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, format, *args):
        pass  # Requests may contain owner-supplied paths or credentials.

    def send_error(self, code, message=None, explain=None):
        # HTTP parser errors normally echo the complete request line in an HTML page.
        self.fail(code, "http_error", self.responses.get(code, ("HTTP error",))[0])

    def reply(self, status, data, headers=()):
        raw = json.dumps(data, ensure_ascii=True, allow_nan=False).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(raw)

    def fail(self, status, code, message, headers=()):
        self.reply(status, {"apiVersion": admin.VERSION, "ok": False,
                            "error": {"code": code, "message": message}}, headers)

    def read_body(self):
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            self.fail(400, "invalid_request", "Supply a fixed Content-Length.")
            return None
        if len(lengths[0]) > 8 or int(lengths[0]) > admin.MAX_REQUEST:
            self.fail(413, "invalid_request", "Input exceeds 64 KiB.")
            # A close with unread request bytes can discard the error body on Windows.
            if len(lengths[0]) <= 8 and int(lengths[0]) <= 2 * admin.MAX_REQUEST:
                self.rfile.read(int(lengths[0]))
            return None
        if self.headers.get_content_type() != "application/json":
            self.fail(415, "invalid_request", "Use application/json.")
            return None
        size = int(lengths[0])
        raw = self.rfile.read(size)
        if len(raw) != size:
            self.fail(400, "invalid_request", "Incomplete request body.")
            return None
        return raw

    def cookie_token(self):
        headers = self.headers.get_all("Cookie", [])
        if len(headers) != 1:
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(headers[0])
        except CookieError:
            return ""
        value = cookie.get(self.server.cookie_name)
        return value.value if value else ""

    def account_cookie(self, token, age):
        return ("Set-Cookie", f"{self.server.cookie_name}={token}; Path={PREFIX}; HttpOnly; SameSite=Strict; Max-Age={age}")

    def principal(self):
        credentials = self.headers.get_all("Authorization", [])
        if credentials:
            if (len(credentials) == 1 and self.server.bearer
                    and compare_digest(credentials[0].encode("latin-1"), self.server.bearer)):
                return {"username": "root", "role": "root", "operations": sorted(admin.OPERATIONS), "expires_at": None}
            return None
        return self.server.operators.session(self.cookie_token())

    def account_route(self, principal):
        route = self.path[len(PREFIX):]
        method = "GET" if route in ("/auth/session", "/operators") else "POST"
        if self.command != method:
            return self.fail(405, "invalid_method", "Use " + method + ".", [("Allow", method)])
        if route.startswith("/operators") and principal["role"] != "root":
            return self.fail(403, "forbidden", "Core administrator permission required.")
        data = {}
        if method == "POST":
            raw = self.read_body()
            if raw is None:
                return
            data = admin.decode_request(raw)
            keys = {"/auth/login": {"username", "password"}, "/auth/logout": set(),
                    "/operators/permissions": {"username", "operations", "revision"}}
            if not isinstance(data, dict) or data.keys() != keys[route]:
                return self.fail(400, "invalid_request", "Invalid account request fields.")
        store = self.server.operators
        headers = []
        if route == "/auth/login":
            token, result = store.login(data["username"], data["password"])
            headers.append(self.account_cookie(token, SESSION_SECONDS))
        elif route == "/auth/logout":
            store.logout(self.cookie_token())
            headers.append(self.account_cookie("", 0))
            result = {"logged_out": True}
        elif route == "/auth/session":
            result = principal
        elif route == "/operators":
            result = store.list()
        else:
            if type(data["revision"]) is not int or data["revision"] < 1:
                return self.fail(400, "invalid_request", "A positive operator revision is required.")
            result = store.permissions(data["username"], data["operations"], data["revision"])
        self.reply(200, {"apiVersion": admin.VERSION, "ok": True, "result": result}, headers)

    def dispatch(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in self.server.hosts:
            return self.fail(400, "invalid_host", "Use the loopback administration address.")
        if self.path.startswith("/admin/") and not self.path.startswith(PREFIX):
            from realm_admin_console import LOGIN_COVER, asset_for
            asset = asset_for(self.path)
            if asset is not None:
                if self.command != "GET":
                    return self.fail(405, "invalid_method", "Use GET.", [("Allow","GET")])
                kind, raw = asset
                cache = "no-store"
                if self.path == LOGIN_COVER:
                    cache = "public, max-age=31536000, immutable"
                    tag = '"' + LOGIN_COVER.rsplit("/", 1)[1] + '"'
                    if self.headers.get("If-None-Match") == tag:
                        self.send_response(304)
                        self.send_header("ETag", tag)
                        self.send_header("Cache-Control", cache)
                        self.end_headers()
                        return
                self.send_response(200)
                if self.path == LOGIN_COVER:
                    self.send_header("ETag", tag)
                self.send_header("Content-Type", kind + "; charset=utf-8" if kind.startswith("text/") else kind)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options","nosniff")
                self.send_header("Referrer-Policy","no-referrer")
                self.end_headers()
                self.wfile.write(raw)
                return
        origins = self.headers.get_all("Origin", [])
        if self.command == "POST" and origins and origins != ["http://" + hosts[0].lower()]:
            return self.fail(403, "invalid_origin", "Use the same-origin local administration page.")
        try:
            principal = self.principal()
            if principal is None and self.path != PREFIX + "/auth/login":
                return self.fail(401, "unauthorized", "Administrator login required.",
                                 [("WWW-Authenticate", 'Bearer realm="OF_SF"')])
            if self.path in {PREFIX + p for p in ("/auth/login","/auth/logout","/auth/session","/operators","/operators/permissions")}:
                return self.account_route(principal)
        except AccessError as error:
            return self.fail(error.status, error.code, str(error))
        except FileNotFoundError:
            return self.fail(404, "not_found", "Unknown administrator.")
        except (ValueError, RecursionError):
            return self.fail(400, "invalid_request", "Invalid administration request.")
        except (OSError, sqlite3.Error):
            return self.fail(500, "storage_error", "Administrator account storage unavailable.")
        allowed = principal["operations"]
        if self.path in (PREFIX + "/schema", PREFIX + "/openapi.json"):
            if self.command != "GET":
                return self.fail(405, "invalid_method", "Use GET.", [("Allow", "GET")])
            if self.path.endswith("/openapi.json"):
                return self.reply(200, openapi(allowed, core=principal["role"] == "root", cookie_name=self.server.cookie_name))
            return self.reply(200, admin.response_for(lambda: {"operations": {k: admin.OPERATIONS[k] for k in allowed},
                                                               "maxInputBytes": admin.MAX_REQUEST}))
        path, separator, query = self.path.partition("?")
        name = path.removeprefix(OPERATIONS)
        spec = admin.OPERATIONS.get(name) if path.startswith(OPERATIONS) else None
        if spec is None:
            return self.fail(404, "unknown_operation", "Unknown administration route.")
        if name not in allowed or (name == "update-warning" and principal["role"] != "root"):
            return self.fail(403, "forbidden", "Missing permission for this operation.")
        expected = "GET" if spec["readOnly"] else "POST"
        if self.command != expected:
            return self.fail(405, "invalid_method", "Use " + expected + ".", [("Allow", expected)])
        values = {}
        if separator:
            if not spec["readOnly"] or not spec["inputSchema"]["properties"]:
                return self.fail(400, "invalid_request", "This operation takes no URL parameters.")
            try:
                for key, value in parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=16):
                    prop = spec["inputSchema"]["properties"].get(key)
                    if prop is None or key in values:
                        raise ValueError("Unknown or duplicate query parameter")
                    values[key] = value if prop["type"] == "string" else json.loads(value)
            except ValueError:
                return self.fail(400, "invalid_request", "Invalid query parameters.")
        if self.command == "POST":
            raw = self.read_body()
            if raw is None:
                return
        tags = self.headers.get_all("If-Match", [])
        if tags and (name not in WRITE_CONFIG or len(tags) != 1 or not re.fullmatch(r'"[a-f0-9]{64}"', tags[0])):
            return self.fail(400, "invalid_request", "Invalid configuration revision.")
        if self.command == "POST":
            try:
                values = admin.decode_request(raw)
            except (ValueError, RecursionError):
                return self.fail(400, "invalid_request", "Invalid request document.")
            if (principal["role"] != "root" and name in ("notice.publish","notice.edit")
                    and isinstance(values, dict) and values.get("images")):
                return self.fail(403, "forbidden", "Only core administrators can publish files from disk.")
        response = admin.response_for(lambda: admin.execute(
            self.server.state, name, values, self.server.request_stop,
            authorize=authorize_operation, expected=tags[0] if tags else None,
            live_capacity=self.server.live_capacity, live_game=self.server.live_game))
        headers = [("ETag", revision(response["result"]))] if response["ok"] and name in READ_CONFIG else []
        self.reply(200 if response["ok"] else STATUS[response["error"]["code"]], response, headers)

    do_GET = do_POST = dispatch


@contextmanager
def listener(configuration, state, request_stop, live_capacity=None, *, live_game=None):
    if configuration is None:
        yield None
        return
    port, bearer = configuration
    with AdminServer(("127.0.0.1", port), Handler) as server:
        server.live_capacity = live_capacity
        server.live_game = live_game
        server.state = state
        server.request_stop = request_stop
        server.bearer = bearer
        server.operators = Operators(state, admin.OPERATIONS)
        server.cookie_name = "of_admin_" + str(server.server_port)
        server.hosts = {f"127.0.0.1:{server.server_port}", f"localhost:{server.server_port}"}
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1},
                                  name="realm-admin-http")
        thread.start()
        try:
            yield thread
        finally:
            server.shutdown()
            thread.join()
