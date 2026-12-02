"""Local control-panel identities, independent of game accounts and portable saves."""
from collections import deque
from contextlib import closing, contextmanager
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time

from realm_accounts import derive, password_bytes, username_key


SESSION_SECONDS = 8 * 3600
INITIAL_PASSWORD = "OverField1314Nya"
_SESSION = re.compile(r"[a-zA-Z0-9_-]{43}\Z", re.ASCII)


class AccessError(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def grantable(operations):
    # These two take an operator-chosen path on the server. Ordinary operators
    # can select an existing resource version, but cannot export host files.
    return {k for k, spec in operations.items() if spec["availability"] != "stopped"
            and k not in {"release.publish", "resources.import"}}


def validated_permissions(values, operations):
    if (not isinstance(values, list) or len(values) > len(operations)
            or not all(isinstance(name, str) for name in values)
            or len(set(values)) != len(values) or not set(values) <= grantable(operations)):
        raise ValueError("Choose distinct operations from grantable_operations.")
    return sorted(values)


class Operators:
    def __init__(self, state, operations):
        # Game backup/restore replaces the realm directory. Restoring a player's
        # world must never restore an old operator password or an old session.
        self.path = state.with_name("." + state.name + ".operators.sqlite3")
        self.operations = operations
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        self.attempts = deque()
        self.lock = threading.Lock()
        self.workers = threading.BoundedSemaphore(2)
        with self.db(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS operators (
                username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('root','operator')),
                salt BLOB NOT NULL, verifier BLOB NOT NULL, permissions TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 1) WITHOUT ROWID""")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                digest BLOB PRIMARY KEY, username TEXT NOT NULL REFERENCES operators(username)
                ON DELETE CASCADE, expires INTEGER NOT NULL) WITHOUT ROWID""")
            db.execute("CREATE INDEX IF NOT EXISTS sessions_by_user ON sessions(username)")
            if not db.execute("SELECT 1 FROM operators LIMIT 1").fetchone():
                self._insert(db, "root", INITIAL_PASSWORD, "root", [])

    @contextmanager
    def db(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db

    def _insert(self, db, username, password, role, permissions):
        if role not in ("root", "operator") or (role == "root" and permissions):
            raise ValueError("Core accounts already have all operations.")
        salt = secrets.token_bytes(16)
        verifier = derive(password_bytes(password), salt)
        try:
            db.execute("INSERT INTO operators(username,role,salt,verifier,permissions) VALUES(?,?,?,?,?)",
                       (username, role, salt, verifier, json.dumps(permissions)))
        except sqlite3.IntegrityError:
            raise FileExistsError("An operator with that name already exists.") from None

    def _public(self, row):
        allowed = self.operations if row["role"] == "root" else grantable(self.operations).intersection(json.loads(row["permissions"]))
        return {"username": row["username"], "role": row["role"], "revision": row["revision"],
                "operations": sorted(allowed)}

    def list(self):
        with self.db() as db:
            accounts = [self._public(row) for row in db.execute("SELECT username,role,permissions,revision FROM operators ORDER BY username")]
        return {"accounts": accounts, "grantable_operations": sorted(grantable(self.operations))}

    def create(self, username, password, role, permissions):
        username = username_key(username)
        allowed = validated_permissions(permissions, self.operations)
        # The first database change is the unique-name INSERT. A deferred
        # transaction lets password hashing run without blocking session writers.
        with self.db() as db:
            db.execute("BEGIN")
            self._insert(db, username, password, role, allowed)
            return self._public(self._get(db, username))

    @staticmethod
    def _get(db, username):
        row = db.execute("SELECT * FROM operators WHERE username=?", (username,)).fetchone()
        if row is None:
            raise FileNotFoundError("Unknown operator.")
        return row

    @staticmethod
    def _revoke(db, username):
        db.execute("UPDATE operators SET revision=revision+1 WHERE username=?", (username,))
        db.execute("DELETE FROM sessions WHERE username=?", (username,))

    def permissions(self, username, permissions, revision=None):
        username = username_key(username)
        allowed = validated_permissions(permissions, self.operations)
        with self.db(write=True) as db:
            row = self._get(db, username)
            if row["role"] != "operator":
                raise AccessError(403, "forbidden", "Only ordinary operator permissions can be edited.")
            if revision is not None and (type(revision) is not int or revision != row["revision"]):
                raise AccessError(409, "revision_conflict", "Operator permissions have changed. Refresh and retry.")
            if json.loads(row["permissions"]) != allowed:
                db.execute("UPDATE operators SET permissions=? WHERE username=?", (json.dumps(allowed), username))
                self._revoke(db, username)
            return self._public(self._get(db, username))

    def set_password(self, username, password):
        username = username_key(username)
        salt = secrets.token_bytes(16)
        verifier = derive(password_bytes(password), salt)
        with self.db(write=True) as db:
            self._get(db, username)
            db.execute("UPDATE operators SET salt=?,verifier=? WHERE username=?", (salt, verifier, username))
            self._revoke(db, username)
        return {"username": username, "changed": True}

    def set_role(self, username, role):
        username = username_key(username)
        if role not in ("root", "operator") or (username == "root" and role != "root"):
            raise ValueError("The built-in root account must retain the core role.")
        with self.db(write=True) as db:
            if self._get(db, username)["role"] != role:
                db.execute("UPDATE operators SET role=?,permissions='[]' WHERE username=?", (role, username))
                self._revoke(db, username)
            return self._public(self._get(db, username))

    def login(self, username, password):
        denied = AccessError(401, "unauthorized", "Incorrect administrator name or password.")
        try:
            username, password = username_key(username), password_bytes(password)
        except ValueError:
            raise denied from None
        # One loopback listener has one local source. Limit both concurrent
        # memory-hard hashes and sustained attempts, including unknown names.
        with self.lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 30 or not self.workers.acquire(blocking=False):
                raise AccessError(429, "rate_limited", "Too many login attempts. Retry shortly.")
            self.attempts.append(now)
        try:
            with self.db() as db:
                row = db.execute("SELECT salt,verifier,revision FROM operators WHERE username=?", (username,)).fetchone()
            candidate = derive(password, row["salt"] if row else bytes(16))
            if not hmac.compare_digest(candidate, row["verifier"] if row else bytes(32)) or row is None:
                raise denied
            token = secrets.token_urlsafe(32)
            now = int(time.time())
            expires = now + SESSION_SECONDS
            with self.db(write=True) as db:
                current = self._get(db, username)
                if row["revision"] != current["revision"]:
                    raise denied
                db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
                db.execute("INSERT INTO sessions VALUES(?,?,?)", (self._digest(token), username, expires))
                return token, dict(self._public(current), expires_at=expires)
        finally:
            self.workers.release()

    @staticmethod
    def _digest(token):
        return hashlib.sha256(token.encode("ascii")).digest()

    def session(self, token):
        if not _SESSION.fullmatch(token):
            return None
        with self.db() as db:
            row = db.execute("""SELECT o.username,o.role,o.permissions,o.revision,s.expires
                          FROM sessions s JOIN operators o ON o.username=s.username
                          WHERE s.digest=? AND s.expires>?""", (self._digest(token), int(time.time()))).fetchone()
        return dict(self._public(row), expires_at=row["expires"]) if row else None

    def logout(self, token):
        if _SESSION.fullmatch(token):
            with self.db(write=True) as db:
                db.execute("DELETE FROM sessions WHERE digest=?", (self._digest(token),))


def arguments(sub):
    commands = sub.add_parser("operators", help="Manage local control-panel accounts").add_subparsers(dest="operator_command", required=True)
    commands.add_parser("list", help="List accounts and available permissions")
    create = commands.add_parser("create", help="Create a local administrator")
    create.add_argument("username")
    create.add_argument("--role", choices=("operator", "root"), default="operator")
    passwd = commands.add_parser("passwd", help="Set a new password and revoke sessions")
    passwd.add_argument("username")
    role = commands.add_parser("role", help="Change role and revoke sessions")
    role.add_argument("username")
    role.add_argument("role", choices=("operator", "root"))
    perms = commands.add_parser("permissions", help="Replace the account's allowed operations")
    perms.add_argument("username")
    for parser in (create, perms):
        parser.add_argument("--allow", action="append", default=[], metavar="OPERATION")
    for parser in (create, passwd):
        parser.add_argument("--password-stdin", action="store_true", help="Read the new password from a single line on stdin")


def command(state, args, operations):
    store = Operators(state, operations)
    action = args.operator_command
    if action == "list":
        return store.list()
    if action == "role":
        return store.set_role(args.username, args.role)
    if action == "permissions":
        return store.permissions(args.username, args.allow)
    if args.password_stdin:
        password = sys.stdin.readline(514).rstrip("\r\n")
    elif sys.stdin.isatty():
        password = getpass.getpass("New administrator password: ")
        if password != getpass.getpass("Confirm password: "):
            raise ValueError("Passwords do not match.")
    else:
        raise ValueError("Use an interactive terminal or --password-stdin.")
    if action == "passwd":
        return store.set_password(args.username, password)
    return store.create(args.username, password, args.role, args.allow)
