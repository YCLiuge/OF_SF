"""Password authentication for independent private-realm accounts."""
from collections import OrderedDict, deque
from contextlib import closing
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from weakref import WeakValueDictionary

from local_identity import SLOT, PROFILE_KEY, _digest, chosen_name, visible_nickname
from profile_issuance import authorizes_game_key

_SCRYPT_LIMITER = threading.BoundedSemaphore(min(32, max(4, os.cpu_count() or 8)))

PREFIX = "/local/v1/accounts/"
ROUTES = {PREFIX+k for k in ("challenge","lookup","check-nickname","register","login","change-password","bind","launch","claim-gift","import-preview","import-apply","import-undo")}
USER = re.compile(r"[A-Za-z0-9_.\-\u3400-\u4dbf\u4e00-\u9fff]{3,40}\Z")
N, R, P = 32768, 8, 1
SALT_SIZE = 16
RESUME = re.compile(r"ofr_[A-Za-z0-9_-]{43}\Z", re.ASCII)
RESUME_TTL = 8 * 3600
RESUME_GRACE = 15 * 60
# Only a launcher that already consumed a valid password login can obtain this receipt.
# It cannot authenticate a game connection; the bridge redeems it after channel verification.
FIRST_LAUNCH_TTL = 3600
PENDING = re.compile(r"ofh_[A-Za-z0-9_-]{43}\Z", re.ASCII)


IMPORT_ROUTES = {PREFIX+k for k in ("import-preview","import-apply","import-undo")}


class AccountError(ValueError):
    def __init__(self,status,code):
        self.status, self.code = status,code
        super().__init__(code)


def initialize(identity):
    with identity._write() as db:
        db.execute("CREATE TABLE IF NOT EXISTS realm_launch_tickets(digest BLOB PRIMARY KEY REFERENCES tickets(ticket_hash) ON DELETE CASCADE) WITHOUT ROWID")
        db.execute("""CREATE TABLE IF NOT EXISTS realm_first_launches(
            slot TEXT PRIMARY KEY REFERENCES profiles(slot) ON DELETE CASCADE,
            digest BLOB NOT NULL UNIQUE REFERENCES tickets(ticket_hash) ON DELETE CASCADE) WITHOUT ROWID""")
        db.execute("CREATE TABLE IF NOT EXISTS realm_pending_names(slot TEXT PRIMARY KEY REFERENCES profiles(slot) ON DELETE CASCADE) WITHOUT ROWID")
        db.execute("CREATE TABLE IF NOT EXISTS realm_named_profiles(slot TEXT PRIMARY KEY REFERENCES profiles(slot) ON DELETE CASCADE) WITHOUT ROWID")
        db.execute("""CREATE TABLE IF NOT EXISTS realm_import_name_reservations(
            name_key TEXT PRIMARY KEY, slot TEXT NOT NULL UNIQUE REFERENCES profiles(slot) ON DELETE CASCADE) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS realm_accounts(
            username TEXT PRIMARY KEY, slot TEXT NOT NULL UNIQUE REFERENCES profiles(slot) ON DELETE CASCADE,
            salt BLOB NOT NULL, verifier BLOB NOT NULL, n INTEGER NOT NULL,r INTEGER NOT NULL,p INTEGER NOT NULL
        ) WITHOUT ROWID""")
        # Supported account letters are Latin ASCII and Han. SQLite NOCASE folds exactly
        # the case-bearing characters of this alphabet, including within a mixed name.
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS realm_account_login ON realm_accounts(username COLLATE NOCASE)")
        db.execute("""CREATE TABLE IF NOT EXISTS realm_native_resume(
            slot TEXT PRIMARY KEY REFERENCES realm_accounts(slot) ON DELETE CASCADE,
            digest BLOB NOT NULL UNIQUE REFERENCES tickets(ticket_hash) ON DELETE CASCADE,
            game_digest BLOB NOT NULL, reconnect_until INTEGER NOT NULL DEFAULT 0,
            resumed INTEGER NOT NULL DEFAULT 0
        ) WITHOUT ROWID""")
        if not any(row[1] == "resumed" for row in db.execute("PRAGMA table_info(realm_native_resume)")):
            db.execute("ALTER TABLE realm_native_resume ADD COLUMN resumed INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS realm_password_epochs(slot TEXT PRIMARY KEY REFERENCES
            realm_accounts(slot) ON DELETE CASCADE, epoch INTEGER NOT NULL) WITHOUT ROWID""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS realm_rotate_password_epoch AFTER UPDATE OF verifier ON realm_accounts
            WHEN NEW.verifier!=OLD.verifier BEGIN INSERT INTO realm_password_epochs VALUES(NEW.slot,1)
            ON CONFLICT(slot) DO UPDATE SET epoch=epoch+1; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS realm_password_changed AFTER UPDATE OF verifier
            ON realm_accounts WHEN NEW.verifier!=OLD.verifier BEGIN
            DELETE FROM tickets WHERE slot=NEW.slot; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS realm_password_removed AFTER DELETE ON realm_accounts
            BEGIN DELETE FROM tickets WHERE slot=OLD.slot; END""")

        db.execute("CREATE TABLE IF NOT EXISTS realm_naming_revisions(version INTEGER PRIMARY KEY)")
        if db.execute("INSERT OR IGNORE INTO realm_naming_revisions VALUES(1)").rowcount:
            # Old deferred slots already have a unique generated name. Keep that name and slot.
            db.execute("DELETE FROM realm_pending_names")
            db.create_function("of_visible_name",1,visible_nickname)
            for slot, in db.execute("SELECT slot FROM profiles WHERE NOT of_visible_name(nickname)").fetchall():
                display,key=recover_name(identity,db,slot)
                db.execute("UPDATE profiles SET nickname=?,name_key=? WHERE slot=?",(display,key,slot))

        db.execute("""CREATE TABLE IF NOT EXISTS realm_first_profiles(
            slot TEXT PRIMARY KEY REFERENCES profiles(slot) ON DELETE CASCADE, birthday TEXT NOT NULL) WITHOUT ROWID""")
        if db.execute("INSERT OR IGNORE INTO realm_naming_revisions VALUES(2)").rowcount:
            # Only registrations without a game character can still be in pre-tutorial setup.
            played = set()
            game = identity.path.parent / "game.sqlite"
            if game.is_file():
                with closing(sqlite3.connect(game.as_uri() + "?mode=ro", uri=True)) as conn:
                    if conn.execute("SELECT 1 FROM sqlite_schema WHERE name='private_slots'").fetchone():
                        played.update(slot for slot, in conn.execute("SELECT slot FROM private_slots"))
            pending = ((slot,) for slot, in db.execute("SELECT slot FROM realm_accounts") if slot not in played)
            db.executemany("INSERT OR IGNORE INTO realm_first_profiles VALUES(?,'')", pending)


def username_spelling(value):
    if not isinstance(value,str) or not 3 <= len(value) <= 40:
        raise AccountError(400,"invalid_username")
    name=unicodedata.normalize("NFKC",value)
    if not USER.fullmatch(name):
        raise AccountError(400,"invalid_username")
    return name


def username_key(value):
    return username_spelling(value).lower()


def password_bytes(p):
    if not isinstance(p,str) or not 8 <= len(p) <= 128:
        raise AccountError(400,"invalid_password")
    try:
        password = p.encode("utf8")
    except UnicodeError:
        raise AccountError(400,"invalid_password") from None
    return password


def credentials(body):
    user=username_spelling(body.get("username"))
    password=password_bytes(body.get("password"))
    # Preserve the legacy representation of ASCII-only accounts.
    return (user.lower() if user.isascii() else user),password


def nickname(text):
    try:
        return chosen_name(text)
    except ValueError:
        raise AccountError(400,"invalid_nickname") from None


def derive(password, salt):
    with _SCRYPT_LIMITER:
        return hashlib.scrypt(password,salt=salt,n=N,r=R,p=P,maxmem=64*1024*1024,dklen=32)


def ticket(identity,db,slot,name):
    now = int(identity._clock())
    value = "oft_" + secrets.token_urlsafe(32)
    db.execute("DELETE FROM tickets WHERE expires<=?",(now,))
    db.execute("INSERT INTO tickets VALUES (?,?,?)",(_digest(value),slot,now+identity.ticket_ttl))
    return {"realm":"overfield-local-v1","slot":slot,"nickname":name,"ticket":value,"expires_in":identity.ticket_ttl}


def matches_played(identity,slot,key):
    game = identity.path.parent/"game.sqlite"
    if not game.is_file():
        return False
    with closing(sqlite3.connect(game.as_uri()+"?mode=ro",uri=True,timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='private_slots'").fetchone():
            return False
        from player_name_index import played_by_other
        return played_by_other(db,slot,key)


def name_taken(identity,db,slot,key):
    reserved=db.execute("""SELECT 1 FROM profiles WHERE name_key=? AND slot!=?
        UNION ALL SELECT 1 FROM realm_import_name_reservations WHERE name_key=? AND slot!=? LIMIT 1""",
        (key,slot,key,slot)).fetchone()
    return bool(reserved) or matches_played(identity,slot,key)


def check_nickname(identity,body):
    if not isinstance(body,dict) or not set(body)<={"nickname","slot"} or "nickname" not in body:
        raise AccountError(400,"invalid_request")
    slot=body.get("slot","")
    if not isinstance(slot,str) or (slot!="" and not SLOT.fullmatch(slot)):
        raise AccountError(400,"invalid_request")
    try:
        display,key=nickname(body["nickname"])
    except AccountError:
        return {"available":False,"code":"invalid_nickname"}
    with closing(sqlite3.connect(identity.path)) as db:
        taken=name_taken(identity,db,slot,key)
    if taken:
        return {"available":False,"code":"nickname_taken"}
    return {"available":True,"nickname":display}


def recover_name(identity,db,slot):
    game=identity.path.parent/"game.sqlite"
    if game.is_file():
        with closing(sqlite3.connect(game.as_uri()+"?mode=ro",uri=True,timeout=2)) as played:
            if played.execute("SELECT 1 FROM sqlite_schema WHERE name='private_slots'").fetchone():
                row=played.execute("""SELECT p.player_name FROM private_slots s JOIN players p
                    ON s.player_id=p.player_id WHERE s.slot=?""",(slot,)).fetchone()
                if row:
                    try:
                        display,key=chosen_name(row[0])
                    except ValueError:
                        pass
                    else:
                        if not name_taken(identity,db,slot,key):
                            return display,key
    return available_generated_name(identity,db,slot)


def available_generated_name(identity,db,slot):
    while True:
        display,key=nickname("队长"+secrets.token_hex(6))
        if not name_taken(identity,db,slot,key):
            return display,key


def register(identity,body,bind):
    keys={"username","password","nickname"} | ({"slot","profile_key"} if bind else set())
    if set(body)!=keys and (bind or set(body)!=keys-{"nickname"}):
        raise AccountError(400,"invalid_request")
    user,password=credentials(body)
    slot=body["slot"] if bind else "ofp_"+secrets.token_hex(16)
    requested=body.get("nickname","")
    automatic=not bind and isinstance(requested,str) and not requested.strip(" ")
    chosen=None if automatic else nickname(requested)
    salt=secrets.token_bytes(SALT_SIZE)
    verifier=derive(password,salt)
    with identity._write() as db:
        if bind:
            secret=body["profile_key"]
            if not isinstance(slot,str) or not SLOT.fullmatch(slot) or not isinstance(secret,str) or not PROFILE_KEY.fullmatch(secret):
                raise AccountError(401,"invalid_credentials")
            row=db.execute("SELECT secret_hash FROM profiles WHERE slot=?",(slot,)).fetchone()
            digest=_digest(secret)
            if not row or not (hmac.compare_digest(digest,row[0]) or authorizes_game_key(db,slot,digest)):
                raise AccountError(401,"invalid_credentials")
            if db.execute("SELECT 1 FROM realm_accounts WHERE slot=?",(slot,)).fetchone():
                raise AccountError(409,"profile_already_bound")
        if db.execute("SELECT 1 FROM realm_accounts WHERE username=? COLLATE NOCASE",(user,)).fetchone():
            raise AccountError(409,"username_taken")
        if chosen is None:
            display,key=available_generated_name(identity,db,slot)
        else:
            display,key=chosen
            if name_taken(identity,db,slot,key):
                raise AccountError(409,"nickname_taken")
        if bind:
            db.execute("UPDATE profiles SET nickname=?,name_key=? WHERE slot=?",(display,key,slot))
        else:
            db.execute("INSERT INTO profiles(slot,secret_hash,nickname,name_key) VALUES(?,?,?,?)",
                       (slot,hashlib.sha256(secrets.token_bytes(32)).digest(),display,key))
        db.execute("INSERT INTO realm_accounts VALUES(?,?,?,?,?,?,?)",(user,slot,salt,verifier,N,R,P))
        if not bind:
            db.execute("INSERT INTO realm_first_profiles VALUES(?,'')",(slot,))
        result=ticket(identity,db,slot,display)
        result["first_profile_required"]=not bind
        result["created"]=True
        return result


def verify_password(identity,user,password):
    with closing(sqlite3.connect(identity.path)) as db:
        row=db.execute("SELECT a.slot,a.salt,a.verifier,a.n,a.r,a.p FROM realm_accounts a WHERE a.username=? COLLATE NOCASE",(user,)).fetchone()
    # Keep the same KDF cost for unknown names. Never run unbounded parameters from stored data.
    candidate=derive(password,row[1] if row else bytes(SALT_SIZE))
    if not hmac.compare_digest(candidate,row[2] if row else bytes(32)) or not row or row[3:]!=(N,R,P):
        raise AccountError(401,"invalid_credentials")
    return row[0],row[2]


def change_password(identity,body):
    if set(body)!={"username","password","new_password"}:
        raise AccountError(400,"invalid_request")
    user,old=credentials(body)
    new=password_bytes(body["new_password"])
    slot,previous=verify_password(identity,user,old)
    if hmac.compare_digest(old,new):
        raise AccountError(400,"password_unchanged")
    salt=secrets.token_bytes(SALT_SIZE)
    verifier=derive(new,salt)
    with identity._write() as db:
        updated=db.execute("""UPDATE realm_accounts SET salt=?,verifier=?,n=?,r=?,p=?
            WHERE username=? COLLATE NOCASE AND slot=? AND verifier=?""",(salt,verifier,N,R,P,user,slot,previous))
        if updated.rowcount!=1:
            raise AccountError(401,"invalid_credentials")
    return {"changed":True,"reauthenticate":True}


def login(identity,body):
    if set(body) not in ({"username","password"}, {"username","password","first_profile"}):
        raise AccountError(400,"invalid_request")
    user,password=credentials(body)
    slot,previous=verify_password(identity,user,password)
    with identity._write() as db:
        current=db.execute("SELECT p.nickname FROM realm_accounts a JOIN profiles p ON p.slot=a.slot WHERE a.username=? COLLATE NOCASE AND a.slot=? AND a.verifier=?",
                           (user,slot,previous)).fetchone()
        if not current:
            raise AccountError(401,"invalid_credentials")
        name = current[0]
        row = db.execute("SELECT birthday FROM realm_first_profiles WHERE slot=?",(slot,)).fetchone()
        required = row == ("",)
        if "first_profile" in body:
            data = body["first_profile"]
            if not isinstance(data,dict) or set(data)!={"nickname","birthday"}:
                raise AccountError(400,"invalid_request")
            name,key = nickname(data["nickname"])
            from player_birthday import normalize
            try:
                birthday = normalize(data["birthday"])
            except ValueError:
                raise AccountError(400,"invalid_birthday") from None
            if not required:
                if current[0]!=name or row!=(birthday,):
                    raise AccountError(409,"first_profile_closed")
            else:
                if name_taken(identity,db,slot,key):
                    raise AccountError(409,"nickname_taken")
                db.execute("UPDATE profiles SET nickname=?,name_key=? WHERE slot=?",(name,key,slot))
                db.execute("UPDATE realm_first_profiles SET birthday=? WHERE slot=?",(birthday,slot))
                required = False
        result = ticket(identity,db,slot,name)
        result["first_profile_required"] = required
        return result


def issue_epoch(conn,slot,login_ticket):
    # Verify the login that initiated issuance again, after acquiring the gameplay writer.
    row=conn.execute("""SELECT coalesce(v.epoch,0) FROM authority.tickets t
        LEFT JOIN authority.realm_password_epochs v ON v.slot=t.slot
        WHERE t.slot=? AND t.ticket_hash=?""",(slot,_digest(login_ticket))).fetchone()
    if not row:
        raise AccountError(401,"invalid_credentials")
    return row[0]


def rename_login(identity,slot,old_name,new_name):
    """Host-only compare-and-set rename. Slot, password material and tickets keep their identity."""
    old=username_key(old_name)
    name=username_spelling(new_name)
    with identity._write() as db:
        row=db.execute("SELECT username FROM realm_accounts WHERE slot=?",(slot,)).fetchone()
        if not row or row[0].lower() not in (old,name.lower()):
            raise AccountError(409,"account_changed")
        if row[0]==name:
            return False
        try:
            db.execute("UPDATE realm_accounts SET username=? WHERE slot=? AND username=?",(name,slot,row[0]))
        except sqlite3.IntegrityError:
            raise AccountError(409,"username_taken") from None
        return True


def prepare_first_launch(identity, value, slot=None):
    from local_identity import TICKET
    if not isinstance(value,str) or not TICKET.fullmatch(value):
        raise AccountError(401,"invalid_credentials")
    now=int(identity._clock())
    digest=_digest(value)
    with identity._write() as db:
        row=db.execute("""SELECT a.slot FROM tickets t JOIN realm_accounts a USING(slot) WHERE
            t.ticket_hash=? AND t.expires>? AND NOT EXISTS(SELECT 1 FROM realm_launch_tickets WHERE digest=t.ticket_hash)""",(digest,now)).fetchone()
        if not row or (slot is not None and slot!=row[0]):
            raise AccountError(401,"invalid_credentials")
        slot=row[0]
        db.execute("DELETE FROM tickets WHERE ticket_hash=? OR ticket_hash=(SELECT digest FROM realm_first_launches WHERE slot=?)",
                   (digest,slot))
        pending="ofh_"+secrets.token_urlsafe(32)
        db.execute("INSERT INTO tickets VALUES(?,?,?)",(_digest(pending),slot,now+FIRST_LAUNCH_TTL))
        db.execute("INSERT INTO realm_first_launches VALUES(?,?)",(slot,_digest(pending)))
    return {"realm":"overfield-local-v1","slot":slot,"pending":pending,"expires_in":FIRST_LAUNCH_TTL}


def consume_first_launch(db, value, now, slot=None):
    if not isinstance(value,str) or not PENDING.fullmatch(value):
        raise AccountError(401,"invalid_credentials")
    digest=_digest(value)
    row=db.execute("""SELECT f.slot FROM realm_first_launches f JOIN tickets t ON t.ticket_hash=f.digest
        WHERE f.digest=? AND t.expires>?""",(digest,now)).fetchone()
    if not row or (slot is not None and slot!=row[0]):
        raise AccountError(401,"invalid_credentials")
    db.execute("DELETE FROM tickets WHERE ticket_hash=?",(digest,))
    return row[0]


def reserve_native(identity,body):
    from local_identity import TICKET
    slot=body.get("slot")
    fields=set(body)-{"slot"}
    if not isinstance(slot,str) or not SLOT.fullmatch(slot) or fields not in ({"ticket"},{"resume"},{"prepare"},{"pending"}):
        raise AccountError(401,"invalid_credentials")
    field=next(iter(fields))
    value=body[field]
    if field=="prepare":
        return prepare_first_launch(identity,value,slot)
    if not isinstance(value,str) or not {"ticket":TICKET,"resume":RESUME,"pending":PENDING}[field].fullmatch(value):
        raise AccountError(401,"invalid_credentials")
    now=int(identity._clock())
    digest=_digest(value)
    with identity._write() as db:
        if field=="pending":
            consume_first_launch(db,value,now,slot)
            expires=now+RESUME_TTL
        elif field=="ticket":
            valid=db.execute("SELECT 1 FROM tickets t JOIN realm_accounts a ON a.slot=t.slot WHERE t.ticket_hash=? AND t.slot=? AND t.expires>? AND NOT EXISTS(SELECT 1 FROM realm_launch_tickets n WHERE n.digest=t.ticket_hash)",(digest,slot,now)).fetchone()
            if not valid:
                raise AccountError(401,"invalid_credentials")
            db.execute("DELETE FROM tickets WHERE ticket_hash=(SELECT digest FROM realm_first_launches WHERE slot=?)",(slot,))
            expires=now+RESUME_TTL
        else:
            row=db.execute("""SELECT t.expires,r.reconnect_until FROM realm_native_resume r JOIN tickets t ON t.ticket_hash=r.digest
                WHERE r.slot=? AND r.digest=? AND t.expires>?""",(slot,digest,now)).fetchone()
            if not row:
                raise AccountError(401,"invalid_credentials")
            if row[1]==0:
                raise AccountError(409,"game_session_active")
            if row[1]<=now:
                raise AccountError(401,"invalid_credentials")
            expires=row[0]
        db.execute("DELETE FROM tickets WHERE ticket_hash=(SELECT game_digest FROM realm_native_resume WHERE slot=?)",(slot,))
        db.execute("DELETE FROM tickets WHERE ticket_hash=(SELECT digest FROM realm_native_resume WHERE slot=?)",(slot,))
        db.execute("DELETE FROM tickets WHERE ticket_hash=? OR expires<=?",(digest,now))
        # One rotating secret per role. It cannot be used as a native gameplay ticket.
        resume="ofr_"+secrets.token_urlsafe(32)
        resume_digest=_digest(resume)
        db.execute("INSERT INTO tickets VALUES(?,?,?)",(resume_digest,slot,expires))
        value="oft_"+secrets.token_urlsafe(32)
        hashed=_digest(value)
        db.execute("INSERT INTO tickets VALUES(?,?,?)",(hashed,slot,now+300))
        db.execute("INSERT INTO realm_launch_tickets VALUES(?)",(hashed,))
        db.execute("INSERT INTO realm_native_resume(slot,digest,game_digest,resumed) VALUES(?,?,?,?)",
                   (slot, resume_digest, hashed, int(field == "resume")))
        return {"realm":"overfield-local-v1","slot":slot,"ticket":value,"expires_in":300,"resume":resume}


def is_native_resume(conn, slot, game_digest):
    if game_digest is None:
        return False
    return conn.execute("""SELECT 1 FROM authority.realm_native_resume
                           WHERE slot=? AND game_digest=? AND resumed=1""",
                        (slot, game_digest)).fetchone() is not None


_end_writers = WeakValueDictionary()
_end_writers_lock = threading.Lock()


def end_native_session(identity,slot,game_digest,*,logout):
    # Let only one disconnect per file contend for SQLite in this process.
    # Account operations and other processes still acquire SQLite's own lock.
    path = getattr(identity, "path", identity)
    with _end_writers_lock:
        writer = _end_writers.get(path)
        if writer is None:
            writer = _end_writers[path] = threading.Lock()
    with writer, identity._write() as db:
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='realm_native_resume'").fetchone():
            if logout:
                db.execute("""DELETE FROM tickets WHERE ticket_hash=(
                    SELECT digest FROM realm_native_resume WHERE slot=? AND game_digest=?)""",(slot,game_digest))
            else:
                db.execute("""UPDATE realm_native_resume SET reconnect_until=?
                    WHERE slot=? AND game_digest=? AND reconnect_until=0""",
                    (int(identity._clock())+RESUME_GRACE,slot,game_digest))


class AccountService:
    def __init__(self,identity):
        from private_gift_service import GiftService
        self.gifts=GiftService()
        from save_import_service import ImportService
        self.imports=ImportService()
        initialize(identity)
        self.identity=identity
        from player_captcha import PlayerCaptcha
        self.captcha=PlayerCaptcha()
        from player_gateway_peer import prepare,source_id,PROXY_LOOPBACKS
        self.gateway_peer_key=prepare(identity)
        self.shared_sources=frozenset(source_id(self.gateway_peer_key,address) for address in PROXY_LOOPBACKS)
        self.workers=threading.BoundedSemaphore(3)
        self.lock=threading.Lock()
        self.attempts=OrderedDict()

    def request(self,path,body,peer,local_bind,tls,open_registration,*,gateway_source=None):
        if not tls and not (ipaddress.ip_address(peer).is_loopback and ipaddress.ip_address(local_bind).is_loopback):
            raise AccountError(403,"secure_transport_required")
        if path==PREFIX+"register" and not open_registration:
            raise AccountError(403,"registration_closed")
        action=path.removeprefix(PREFIX)
        now=time.monotonic()
        bucket, limit = peer, 30
        shared=gateway_source in self.shared_sources
        if gateway_source is not None:
            family = "login" if action=="change-password" else (action if action in ("challenge","lookup","check-nickname","register","login") else "other")
            bucket = (gateway_source, family)
            if shared:
                limit=300 if family=="check-nickname" else (120 if family in ("challenge","lookup","register") else 240)
            else:
                limit=6 if family=="register" else (60 if family=="check-nickname" else 30)
        elif action=="check-nickname":
            limit=60
        with self.lock:
            if bucket not in self.attempts and len(self.attempts)>=4096:
                self.attempts=OrderedDict((k,v) for k,v in self.attempts.items() if v and v[-1]>=now-60)
                if len(self.attempts)>=4096:
                    raise AccountError(429,"rate_limited")
            hits=self.attempts.setdefault(bucket,deque())
            self.attempts.move_to_end(bucket)
            while hits and hits[0]<now-60:
                hits.popleft()
            if len(hits)>=limit:
                raise AccountError(429,"rate_limited")
            if not self.workers.acquire(False):
                raise AccountError(429,"rate_limited")
            hits.append(now)
        try:
            public=gateway_source is not None or not ipaddress.ip_address(peer).is_loopback
            source=gateway_source or peer
            if action=="challenge":
                return self.captcha.issue(body,source,shared=shared)
            if action=="lookup":
                from player_captcha import username
                form=dict(body)
                user=username(form)
                self.captcha.verify(form,user,source,"lookup",True)
                if set(form)!={"username"}:raise AccountError(400,"invalid_request")
                with closing(sqlite3.connect(self.identity.path)) as db:
                    exists=db.execute("SELECT 1 FROM realm_accounts WHERE username=? COLLATE NOCASE",(user,)).fetchone() is not None
                return self.captcha.lookup_proof(source,user,exists)
            if action=="check-nickname":
                return check_nickname(self.identity,body)
            if path==PREFIX+"launch":
                return reserve_native(self.identity,body)
            if path==PREFIX+"claim-gift":
                return self.gifts.claim(body)
            if path in IMPORT_ROUTES:
                return self.imports.request(path.removeprefix(PREFIX),body)
            from player_captcha import username
            user=username(body)
            form=dict(body)
            signing_in=action in ("login","change-password")
            required=public and (not signing_in or self.captcha.login_challenge(source,user,shared=shared))
            self.captcha.verify(form,user,source,action if signing_in else "register",required)
            try:
                if action=="change-password":
                    result=change_password(self.identity,form)
                else:
                    result=login(self.identity,form) if signing_in else register(self.identity,form,action=="bind")
            except AccountError as error:
                if signing_in and public and error.code=="invalid_credentials":
                    self.captcha.failed(source,user)
                raise
            if signing_in and public:self.captcha.succeeded(source,user)
            if action=="change-password":return result
            if self.gifts.game is not None:
                result.update(self.gifts.issue(result["slot"],result["ticket"]))
            if self.imports.game is not None:
                result.update(self.imports.issue(result["slot"],result["ticket"]))
            return result
        finally:
            self.workers.release()

