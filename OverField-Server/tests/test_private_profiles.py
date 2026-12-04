"""Local-only tests for private profiles, separate game tickets and relocation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import tempfile
import sqlite3
import hashlib
import subprocess
import sys
from threading import Thread
import unittest
from unittest.mock import patch

from local_identity import APPLICATION_ID, InvalidProfile, InvalidTicket, LocalIdentity, NicknameUnavailable
from private_profiles import REALM, create_profile_server


@contextmanager
def serve(identity, **kwargs):
    service = create_profile_server(identity, port=0, **kwargs)
    thread = Thread(target=service.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield service.server_port
    finally:
        service.shutdown()
        service.server_close()
        thread.join()


def request(port, verb, path, payload=None, extra=None):
    conn=HTTPConnection("127.0.0.1", port, timeout=4)
    headers={"Content-Type":"application/json", **(extra or {})}
    raw = json.dumps(payload).encode("utf-8") if payload is not None else None
    try:
        conn.request(verb, path, raw, headers)
        response=conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"identity.sqlite3"
        self.now=1000
        self.ids=LocalIdentity(self.path,clock=lambda:self.now)

    def test_optional_public_player_ports(self):
        with patch.dict(os.environ):
            os.environ.pop("OF_PLAYER_PUBLIC_PORTS", None)
            os.environ.pop("OF_PLAYER_PUBLIC_ENDPOINTS", None)
            with serve(self.ids) as port:
                status, legacy = request(port, "GET", "/local/v1/region")
            self.assertEqual(status, 200)
            self.assertNotIn("public_ports", legacy)
            self.assertNotIn("public_endpoints", legacy)
            self.assertNotIn("realm_id", legacy)

            os.environ["OF_PLAYER_PUBLIC_PORTS"] = "18443, 443, 65535, 1, 40443, 8443, 28443, 38443"
            with serve(self.ids) as port:
                del os.environ["OF_PLAYER_PUBLIC_PORTS"]
                status, region = request(port, "GET", "/local/v1/region")
            self.assertEqual(status, 200)
            self.assertRegex(region.pop("realm_id"), r"^[0-9a-f]{32}$")
            self.assertEqual(region, dict(legacy, public_ports=[18443, 443, 65535, 1, 40443, 8443, 28443, 38443]))

            os.environ["OF_PLAYER_PUBLIC_PORTS"] = " "
            with serve(self.ids) as port:
                self.assertEqual(request(port, "GET", "/local/v1/region"), (200, legacy))

    def test_public_player_endpoints_and_realm_identity(self):
        configured = "https://One.Example:20443/, https://two.example, https://[2001:DB8::1]:28443"
        expected = ["https://one.example:20443", "https://two.example:443", "https://[2001:db8::1]:28443"]
        with patch.dict(os.environ, OF_PLAYER_PUBLIC_PORTS="", OF_PLAYER_PUBLIC_ENDPOINTS=configured):
            with serve(self.ids) as port:
                status, region = request(port, "GET", "/local/v1/region")
            self.assertEqual(status, 200)
            self.assertNotIn("public_ports", region)
            self.assertEqual(region["public_endpoints"], expected)
            self.assertRegex(region["realm_id"], r"^[0-9a-f]{32}$")

            os.environ["OF_PLAYER_PUBLIC_ENDPOINTS"] = "https://replacement.example:20443"
            with serve(LocalIdentity(self.path)) as port:
                _, restarted = request(port, "GET", "/local/v1/region")
            self.assertEqual(restarted["realm_id"], region["realm_id"])
            self.assertEqual(restarted["public_endpoints"], ["https://replacement.example:20443"])

            with serve(LocalIdentity(self.path.with_name("another-realm.sqlite3"))) as port:
                _, other = request(port, "GET", "/local/v1/region")
            self.assertNotEqual(other["realm_id"], region["realm_id"])

    def test_invalid_public_player_ports_fail_startup(self):
        for configured in ("443,00443", "443,", "443,,18443", "1,2,3,4,5,6,7,8,9", "0", "65536", "-1",
                           "+443", "8.0", "４４３", "gateway.example:443"):
            with self.subTest(configured=configured), patch.dict(os.environ, OF_PLAYER_PUBLIC_PORTS=configured):
                with self.assertRaisesRegex(ValueError, "OF_PLAYER_PUBLIC_PORTS"), closing(create_profile_server(self.ids, port=0)):
                    pass

    def test_invalid_public_player_endpoints_fail_startup(self):
        for configured in ("http://one.example", "one.example:443", "https://one.example:0", "https://one.example:65536",
                           "https://one.example:", "https://one.example/private", "https://one.example/#",
                           "https://one.example/?", "https://user:secret@one.example", "https://one.example,",
                           "https://ONE.EXAMPLE:443/,https://one.example", "https://[2001:db8::1]bad:443",
                           "https://one.ex\nample", "https://bad_host.example"):
            with self.subTest(configured=configured), patch.dict(os.environ, OF_PLAYER_PUBLIC_PORTS="",
                                                                  OF_PLAYER_PUBLIC_ENDPOINTS=configured):
                with self.assertRaisesRegex(ValueError, r"^OF_PLAYER_PUBLIC_ENDPOINTS.*commas\.$"), \
                        closing(create_profile_server(self.ids, port=0)):
                    pass

        configured = "https://one.example,https://two.example"
        with patch.dict(os.environ, OF_PLAYER_PUBLIC_PORTS="18443", OF_PLAYER_PUBLIC_ENDPOINTS=configured):
            with self.assertRaisesRegex(ValueError, "list every line"), closing(create_profile_server(self.ids, port=0)):
                pass

    def test_optional_content_catalog(self):
        path = self.path.parent / "of-contracts-content.json"
        chess = {"id": "jianx14.chess", "kind": "minigame", "title": "中国象棋", "entry": "jianx14.chess"}
        guide = {"id": "ofsf.fishing", "kind": "guide", "title": "钓鱼", "text": "一、选竿\n二、选饵 🐟"}
        catalog = {"contract_version": "0.1.0", "items": [chess, guide]}
        route = "/of-contracts/v1/content"
        def publish(data):
            tmp = path.with_suffix(".new")
            tmp.write_bytes(data)
            tmp.replace(path)
        with serve(self.ids) as port:
            self.assertEqual(request(port, "GET", route), (200, dict(catalog, items=[])))
            for data in (b"{}", b"x" * 65537, b"{", b'{"contract_version":"0.1.0","items":[],"items":[]}',
                         br'{"contract_version":"0.1.0","items":[{"id":"def.x","title":"\ud800","kind":"guide","text":"Hi"}]}'):
                publish(data)
                self.assertEqual(request(port, "GET", route), (503, {"error": "content_catalog_unavailable"}))
                self.assertEqual(request(port, "GET", route.replace("content", "realm"))[0], 503)
            for items in ([chess, chess], [dict(chess, entry="http://example.invalid")], [dict(chess, entry="")],
                          [dict(guide, entry="jianx14.chess")], [dict(guide, text="a\tb")], [dict(guide, text="鱼"*2049)],
                          [dict(chess, id="bad")], [dict(chess, kind="unknown")], [dict(chess, title="x"*81)],
                          [dict(chess, id="demo.x" + str(n)) for n in range(129)]):
                publish(json.dumps(dict(catalog,items=items)).encode())
                self.assertEqual(request(port, "GET", route)[0], 503)
            self.assertEqual(request(port, "GET", "/local/v1/region")[0], 200)
            publish(json.dumps(catalog, ensure_ascii=False).encode("utf-8-sig"))
            self.assertEqual(request(port, "GET", route), (200, catalog))
            self.assertEqual(request(port, "GET", route, extra={"Cookie":"a=b"})[0], 403)
            self.assertEqual(request(port, "POST", route, {})[0], 404)
            path.unlink()
            self.assertEqual(request(port, "GET", route), (200, dict(catalog, items=[])))

    def test_sessions(self):
        a, key = self.ids.create_profile()
        b, other = self.ids.create_profile()
        with self.assertRaises(InvalidProfile): self.ids.issue_ticket(a, other)
        with self.assertRaises(InvalidProfile): self.ids.issue_ticket(b, key)
        ticket=self.ids.issue_ticket(a,key)
        raw=self.path.read_bytes()
        self.assertNotIn(ticket.encode("ascii"),raw)
        self.assertNotIn(key.encode("ascii"),raw)
        self.assertEqual(self.ids.resolve_ticket(ticket),a)
        with self.assertRaises(InvalidTicket): self.ids.resolve_ticket(ticket)
        with self.assertRaises(InvalidTicket): self.ids.resolve_ticket(key)

    def test_expires_including_boundary(self):
        a,key=self.ids.create_profile()
        t=self.ids.issue_ticket(a,key)
        self.now+=90
        with self.assertRaises(InvalidTicket): self.ids.resolve_ticket(t)
        new=self.ids.issue_ticket(a,key)
        self.now+=89
        self.assertEqual(self.ids.resolve_ticket(new),a)

    def test_names_and_legacy_migration(self):
        slot,key=self.ids.create_profile("  海边  ")
        self.assertEqual(self.ids.profile_name(slot), "海边")
        with self.assertRaises(NicknameUnavailable):
            self.ids.create_profile("海边")
        with self.assertRaises(ValueError):
            self.ids.create_profile(" ")
        old=Path(self.tmp.name)/"legacy.sqlite"
        with closing(sqlite3.connect(old)) as db, db:
            db.execute("CREATE TABLE profiles(slot TEXT PRIMARY KEY,secret_hash BLOB NOT NULL) WITHOUT ROWID")
            db.execute("CREATE TABLE tickets(ticket_hash BLOB PRIMARY KEY,slot TEXT NOT NULL,expires INTEGER NOT NULL) WITHOUT ROWID")
            db.execute("INSERT INTO profiles VALUES(?,?)",(slot,hashlib.sha256(key.encode()).digest()))
            db.execute(f"PRAGMA application_id={APPLICATION_ID}")
            db.execute("PRAGMA user_version=1")
        migrated=LocalIdentity(old)
        generated=migrated.profile_name(slot)
        self.assertTrue(generated.strip())
        self.assertEqual(migrated.resolve_ticket(migrated.issue_ticket(slot,key)),slot)
        self.assertEqual(LocalIdentity(old).profile_name(slot),generated)

    def test_private_cli(self):
        directory=Path(self.tmp.name)/"provision"
        file=Path(self.tmp.name)/"profile.json"
        service=Path(__import__("private_profiles").__file__).resolve()
        args=[sys.executable,"-B",str(service),"--state",str(directory),"--nickname","海星","--create-profile",str(file)]
        result=subprocess.run(args,capture_output=True,check=True)
        data=json.loads(file.read_bytes())
        self.assertEqual(data["nickname"],"海星")
        self.assertNotIn(data["profile_key"].encode(),result.stdout+result.stderr)
        self.assertNotEqual(subprocess.run(args,capture_output=True).returncode,0)
        with serve(LocalIdentity(directory/"identity.sqlite3"),allow_registration=False) as port:
            self.assertEqual(request(port,"POST","/local/v1/profiles",{})[0],403)
            status,session=request(port,"POST","/local/v1/sessions",{k:data[k] for k in ("slot","profile_key")})
            self.assertEqual((status,session["nickname"]),(200,"海星"))

    def test_parallel_consume(self):
        a,key=self.ids.create_profile()
        t=self.ids.issue_ticket(a,key)
        def consume(_):
            try:
                return self.ids.resolve_ticket(t)
            except InvalidTicket:
                return None
        with ThreadPoolExecutor(max_workers=8) as workers:
            results=list(workers.map(consume,range(8)))
        self.assertEqual(results.count(a),1)
        self.assertEqual(results.count(None),7)

    def test_cold_relocation(self):
        a,key=self.ids.create_profile()
        used=self.ids.issue_ticket(a,key)
        self.assertEqual(self.ids.resolve_ticket(used),a)
        relocated=Path(self.tmp.name)/"relocated"
        relocated.mkdir()
        path=relocated/self.path.name
        shutil.copyfile(self.path,path)  # All writers have closed cleanly before copying.
        recovered=LocalIdentity(path, clock=lambda:self.now)
        with self.assertRaises(InvalidTicket): recovered.resolve_ticket(used)
        self.assertEqual(recovered.resolve_ticket(recovered.issue_ticket(a,key)),a)
        foreign=LocalIdentity(Path(self.tmp.name)/"other.sqlite3")
        with self.assertRaises(InvalidProfile): foreign.issue_ticket(a,key)

    def test_http_flow(self):
        with serve(self.ids,game_host="game.test",game_port=22222,allowed_hosts=["profiles.test"]) as port:
            st,region=request(port,"GET","/local/v1/region",extra={"Host":"profiles.test"})
            self.assertEqual((st,region["realm"],region["game_host"],region["game_port"]),(200,REALM,"game.test",22222))
            self.assertEqual(region["game_protocol"],"overfield-packethead-protobuf")
            st,profile=request(port,"POST","/local/v1/profiles",{"nickname":"海风"})
            self.assertEqual((st,profile["nickname"]),(201,"海风"))
            self.assertEqual(request(port,"POST","/local/v1/profiles",{"nickname":"海风"})[0],409)
            auth={k:profile[k] for k in ("slot","profile_key")}
            st,session=request(port,"POST","/local/v1/sessions",auth)
            self.assertEqual(st,200)
            self.assertEqual(session["region"],region)
            self.assertEqual(self.ids.resolve_ticket(session["ticket"]),profile["slot"])
            # These requests reject headers before reading a body.
            for host in ("other.example","127.0.0.1@other","fake.invalid:443","[::1]@example"):
                self.assertEqual(request(port,"POST","/local/v1/profiles",extra={"Host":host})[0],403)
            self.assertEqual(request(port,"POST","/local/v1/profiles",extra={"Origin":"null"})[0],403)
            self.assertEqual(request(port,"POST","/local/v1/profiles",{"extra":"x"})[0],400)
            self.assertEqual(request(port,"POST","/local/v1/sessions",{"provider":"third-party"})[0],400)
            self.assertEqual(request(port,"POST","/local/v1/sessions",{"slot":"unknown","profile_key":"invalid"})[0],401)
            self.assertEqual(request(port,"POST","/local/v1/sessions",{"slot":"x"*3000})[0],413)
        with serve(self.ids,allow_registration=False) as port:
            self.assertEqual(request(port,"POST","/local/v1/profiles",{})[0],403)
            self.assertEqual(request(port,"POST","/local/v1/sessions",auth)[0],200)


if __name__=="__main__":
    unittest.main()

