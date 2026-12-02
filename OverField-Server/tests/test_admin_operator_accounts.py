"""Exercise local CLI provisioning, real HTTP sessions and per-operation authorization."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import http.client
import json
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import realm_admin
import realm_admin_http as api
from realm_admin_accounts import INITIAL_PASSWORD, Operators


def cli(state, *args, password=None, expected=0):
    result = subprocess.run([sys.executable, "-B", str(ROOT / "of.py"), "--state", str(state),
                             "admin", "operators", *args], capture_output=True, timeout=20,
                            input=None if password is None else (password + "\n").encode("utf-8"))
    assert result.returncode == expected, (result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def run(root):
    state = root / "realm"
    operator_password = secrets.token_urlsafe(18)
    with closing(socket.socket()) as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    config = api.configuration((), {"OF_ADMIN_PORT": str(port)})
    assert config == (port, None)

    def request(method, path, data=None, *, cookie="", origin=None, expected=200, extra=None):
        headers = {"Content-Type":"application/json"}
        if cookie:
            headers["Cookie"] = cookie
        if origin:
            headers["Origin"] = origin
        headers.update(extra or {})
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request(method, api.PREFIX + path, None if data is None else json.dumps(data), headers)
            reply = conn.getresponse()
            body = json.loads(reply.read())
            assert reply.status == expected, (method, path, reply.status, body)
            return body, reply.getheader("Set-Cookie")

    def login(username, password):
        body, cookie = request("POST", "/auth/login", {"username":username,"password":password})
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/admin/v1" in cookie
        identity = body["result"]
        assert identity["expires_at"] > 0 and "password" not in identity
        return cookie.split(";")[0], identity

    def update(cookie, operations, revision, expected=200):
        body, _ = request("POST", "/operators/permissions",
                          {"username":"helper","operations":operations,"revision":revision},
                          cookie=cookie, expected=expected)
        return body

    with api.listener(config, state, lambda _:None):
        root_cookie, core = login("root", INITIAL_PASSWORD)
        assert core["role"] == "root" and set(core["operations"]) == realm_admin.OPERATIONS.keys()
        request("GET", "/auth/session", expected=401)
        request("POST", "/auth/login", {"username":"root","password":"invalid-password"}, expected=401)
        request("POST", "/auth/login", {"username":"root","password":INITIAL_PASSWORD},
                origin="http://other.example", expected=403)
        request("POST", "/auth/register", {"username":"root","password":"arbitrary-password"}, expected=401)
        request("POST", "/auth/register", {}, cookie=root_cookie, expected=404)
        created = cli(state, "create", "Helper", "--password-stdin", password=operator_password)["result"]
        assert created["role"] == "operator" and created["operations"] == []
        assert not cli(state, "create", "helper", "--password-stdin", password=operator_password, expected=1)["ok"]
        operator_cookie, operator = login("Helper", operator_password)
        assert operator["username"] == "helper" and operator["operations"] == []
        request("GET", "/operators", cookie=operator_cookie, expected=403)
        request("GET", "/operations/realm.status", cookie=operator_cookie, expected=403)
        update(operator_cookie, ["mail.send"], created["revision"], 403)
        listed = request("GET", "/operators", cookie=root_cookie)[0]["result"]
        assert {a["username"] for a in listed["accounts"]} == {"helper", "root"}
        assert all(not {"salt", "verifier", "password"}.intersection(a) for a in listed["accounts"])
        assert "state.restore" not in listed["grantable_operations"]
        update(root_cookie, ["release.publish"], created["revision"], 400)
        request("POST", "/operators/permissions", {"username":"root","revision":1,"operations":[]},
                cookie=root_cookie, expected=403)
        request("POST", "/operators/permissions", {"username":"helper","revision":None,"operations":[]},
                cookie=root_cookie, expected=400)

        allowed = ["realm.status", "notice.publish"]
        rights = update(root_cookie, allowed, created["revision"])["result"]
        update(root_cookie, [], created["revision"], 409)
        request("GET", "/auth/session", cookie=operator_cookie, expected=401)
        operator_cookie, operator = login("helper", operator_password)
        assert set(operator["operations"]) == set(allowed)
        schema = request("GET", "/schema", cookie=operator_cookie)[0]["result"]
        document = request("GET", "/openapi.json", cookie=operator_cookie)[0]
        assert "/admin/v1/operators" not in document["paths"] and set(schema["operations"]) == set(allowed)
        request("GET", "/operations/realm.status", cookie=operator_cookie)
        request("POST", "/operations/realm.stop", {}, cookie=operator_cookie, expected=403)
        request("POST", "/operations/notice.publish", {"title":"x","body":"x","images":["fake.png"]},
                cookie=operator_cookie, expected=403)
        request("GET", "/auth/session", cookie=root_cookie, extra={"Authorization":"Bearer invalid"}, expected=401)
        # Only one concurrent revision may win. Both requests use the same actual HTTP endpoint.
        def race(ops):
            try:
                return update(root_cookie, ops, rights["revision"])["ok"]
            except AssertionError as error:
                assert error.args[0][2] == 409, error
                return False
        with ThreadPoolExecutor(2) as executor:
            assert sorted(executor.map(race, (["realm.status"], ["notice.publish"]))) == [False, True]
        request("GET", "/auth/session", cookie=operator_cookie, expected=401)
        operator_cookie, _ = login("helper", operator_password)
        token = operator_cookie.split("=", 1)[1]
        store = Operators(state, realm_admin.OPERATIONS)
        assert store.path.parent == state.parent
        with closing(sqlite3.connect(store.path)) as db, db:
            hashed = hashlib.sha256(token.encode("ascii")).digest()
            assert db.execute("SELECT digest FROM sessions WHERE digest=?", (hashed,)).fetchone() == (hashed,)
            db.execute("UPDATE sessions SET expires=0 WHERE digest=?", (hashed,))
        request("GET", "/auth/session", cookie=operator_cookie, expected=401)
        operator_cookie, _ = login("helper", operator_password)
        logged_out, clear = request("POST", "/auth/logout", {}, cookie=operator_cookie)
        assert logged_out["result"]["logged_out"] and "Max-Age=0" in clear
        request("GET", "/auth/session", cookie=operator_cookie, expected=401)
        new_root_password = secrets.token_urlsafe(20)
        cli(state, "passwd", "root", "--password-stdin", password=new_root_password)
        request("GET", "/auth/session", cookie=root_cookie, expected=401)
        assert not cli(state, "role", "root", "operator", expected=1)["ok"]
        cli(state, "role", "helper", "root")
        assert login("helper", operator_password)[1]["role"] == "root"
        cli(state, "role", "helper", "operator")
        assert login("helper", operator_password)[1]["operations"] == []
    with api.listener(config, state, lambda _:None):
        request("POST", "/auth/login", {"username":"root","password":INITIAL_PASSWORD}, expected=401)
        assert login("root", new_root_password)[1]["role"] == "root"
    # The management account may take time to hash. Other sessions must still
    # be able to acquire a write transaction before the new account is inserted.
    from realm_admin_accounts import derive
    def verify_writer_available(password, salt):
        with closing(sqlite3.connect(store.path, timeout=0)) as other:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        return derive(password, salt)
    with patch("realm_admin_accounts.derive", side_effect=verify_writer_available):
        assert store.create("concurrent", operator_password, "operator", [])["role"] == "operator"
    raw = store.path.read_bytes()
    assert all(secret.encode("ascii") not in raw for secret in (INITIAL_PASSWORD, new_root_password, operator_password, token))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resources")
    parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
    print("PASS local panel accounts, explicit grants, session rotation, expiry, logout and concurrent edits.")
