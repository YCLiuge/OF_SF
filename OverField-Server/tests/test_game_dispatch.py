"""Exercise real HTTP with optional mounted TapTap client (read-only)."""
import argparse
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from concurrent.futures import ThreadPoolExecutor
import unittest

from game_dispatch import Assets, BUILD, PATCH, NOVEMBER_PATCH, EVENING_PATCH, PATCH_BUNDLES, VERSION, PREFIX, GameDispatch


@contextmanager
def listening(dispatch, maintenance=None):
    from local_identity import LocalIdentity
    from private_profiles import create_profile_server
    with TemporaryDirectory() as state:
        identity=LocalIdentity(Path(state)/"identity.sqlite3")
        service=create_profile_server(identity,port=0)
        if maintenance is not None:
            service.maintenance = maintenance
        service.game_dispatch=dispatch
        thread=Thread(target=service.serve_forever,kwargs={"poll_interval":0.02},daemon=True)
        thread.start()
        try:
            yield service.server_port
        finally:
            service.shutdown()
            service.server_close()
            thread.join()


def http(port, method, path, data=None, headers=None):
    c=HTTPConnection("127.0.0.1",port,timeout=15)
    try:
        c.request(method,path,body=data,headers=headers or {})
        r=c.getresponse()
        return r.status,dict(r.getheaders()),r.read()
    finally:
        c.close()


class PublicDiscovery(unittest.TestCase):
    def setUp(self):
        self.dispatch=GameDispatch("http://127.0.0.1:18881","127.0.0.1",11033,region_name="本服")

    def test_region_list_and_gate(self):
        with listening(self.dispatch) as port:
            code,_,also=http(port,"POST","/private-game/dispatch/get_login_url_list")
            self.assertEqual(code,200)
            self.assertEqual(http(port,"POST","/private-game/local/v1/sessions",data=b"{}")[0],404)
            code,_,body=http(port,"POST","/dispatch/get_login_url_list")
            self.assertEqual((code,json.loads(body)),(200,{"LoginUrlList":[{"loginUrl":"http://127.0.0.1:18881","name":"本服"}]}))
            code,_,body=http(port,"POST","/dispatch/region_info",data=b"ignored")
            d=json.loads(body)
            self.assertEqual((code,d["gate_tcp_ip"],d["gate_tcp_port"],d["currentVersion"]),(200,"127.0.0.1",11033,VERSION))
            self.assertTrue(d["is_server_open"])

    def test_published_files_and_cached_releases_during_another_build(self):
        from realm_resource_versions import CODE_BUNDLES

        assets = Assets.__new__(Assets)
        assets.plaza_lock = Lock()
        assets.plaza_version = "issued"
        assets.plaza_versions = {"issued": {"portrait.bundle": b"art"}}
        release = next(iter(CODE_BUNDLES))
        self.dispatch.release_views[release] = assets
        with ThreadPoolExecutor(max_workers=2) as pool:
            # Hold the same writer locks used by select_plaza and resource_view.
            # Readers of already issued resources must finish before we release them.
            with assets.plaza_lock, self.dispatch.release_lock:
                file = pool.submit(assets.open, "portrait.bundle")
                view = pool.submit(self.dispatch.resource_view, release)
                self.assertIs(view.result(timeout=3), assets)
                with file.result(timeout=3) as stream:
                    self.assertEqual(stream.read(), b"art")

    def test_empty_mount_and_other_paths(self):
        with listening(self.dispatch) as port:
            code,_,body=http(port,"POST","/dispatch/client_hot_update")
            self.assertEqual(code,503)
            self.assertIs(json.loads(body)["status"],False)
            self.assertEqual(http(port,"GET",f"/Resources/{BUILD}/{PREFIX}.version")[0],404)
            self.assertEqual(http(port,"GET","/dispatch/region_info")[0],405)
            self.assertEqual(http(port,"POST","/open/oauth")[0],404)
            self.assertEqual(http(port,"POST","/dispatch/region_info",headers={"Cookie":"synthetic=test"})[0],403)
            self.assertEqual(http(port,"GET","/local/v1/region")[0],200)

    def test_notice_contracts(self):
        with listening(self.dispatch) as port:
            status, _, body=http(port,"POST","/dispatch/get_notice_url_list")
            self.assertEqual((status,json.loads(body)),(200,{"data":[]}))
            status, _, body=http(port,"POST","/dispatch/get_notice_list")
            notices=json.loads(body)
            self.assertEqual((status,notices["data"]),(200,[]))
            self.assertGreater(notices["serverTime"],1_600_000_000_000)

    def test_packaged_channel_fingerprints_and_resource_catalog(self):
        from client_build_catalog import channel_records, RESOURCE_SERIES
        records = {record["id"]: record for record in channel_records()}
        channel = records["bilibili-cn-1.1.12"]
        series = RESOURCE_SERIES[channel["build"]]
        self.assertNotEqual(series.build, BUILD)
        self.assertEqual(series.base_digest, channel["bundled_manifest_sha256"])
        self.assertEqual(series.patches["2026-11-25-19-54-31"].bundle_count, 8936)
        self.assertNotIn(EVENING_PATCH, series.patches)
        self.assertEqual(series.patches["2026-11-25-19-54-31"][1], PATCH_BUNDLES[EVENING_PATCH])
        steam=records["steam-global-26178963"]
        original=RESOURCE_SERIES[steam["build"]]
        self.assertIn(original.build, original.patches)
        self.assertEqual(original.patches[original.build].bundle_count, 9809)
        self.assertEqual(original.patches["2026-11-25-17-28-12"].bundle_count, 9814)
        self.assertFalse(original.edit_plaza)


    def test_distinct_verified_resource_series(self):
        from client_build_catalog import RESOURCE_SERIES, ResourcePatch, ResourceSeries
        from unittest.mock import patch
        import struct

        build, version = "2025-01-01-00-00-00", "2025-02-01-00-00-00"
        bundle = b"synthetic game asset"
        bundle_id = hashlib.md5(bundle).hexdigest()
        blob = b"test.bundle" + bytes(4) + b"\x20\x00" + bundle_id.encode() + b"\x08\x00aabbccdd" + struct.pack("<Q", len(bundle))
        original = b"synthetic base manifest"
        definition = ResourceSeries(build, hashlib.sha256(original).hexdigest(),
                                    {version: ResourcePatch(hashlib.sha256(blob).hexdigest(), bundle_id, 1)})
        with TemporaryDirectory() as folder, patch.dict(RESOURCE_SERIES, {build:definition}):
            root = Path(folder)
            data = root/"launcher_Data"
            base = data/"StreamingAssets/yoo/DefaultPackage"
            cache = data/"yoo/DefaultPackage/ManifestFiles"
            base.mkdir(parents=True); cache.mkdir(parents=True)
            (root/"version").write_text(build,encoding="ascii")
            (cache/(PREFIX+".version")).write_text(version,encoding="ascii")
            for directory, stamp, content in ((cache,version,blob),(base,build,original)):
                (directory/(PREFIX+"_"+stamp+".bytes")).write_bytes(content)
                (directory/(PREFIX+"_"+stamp+".hash")).write_text(hashlib.md5(content).hexdigest(),encoding="ascii")
            original_file = base/(bundle_id+".bundle")
            original_file.write_bytes(bundle)
            cached_file = cache.parent/"CacheFiles"/bundle_id[:2]/bundle_id/"__data"
            cached_file.parent.mkdir(parents=True)
            cached_file.write_bytes(b"X"*len(bundle))
            dispatch = GameDispatch("http://127.0.0.1:18881","127.0.0.1",11033,client_root=root)
            with listening(dispatch) as port:
                code, _, payload = http(port,"POST","/dispatch/client_hot_update")
                self.assertEqual((code, json.loads(payload)["currentVersion"]), (200, build+"_"+version))
                route = "/Resources/"+build+"/"+bundle_id+".bundle"
                # Same-size corrupt preferred cache with valid packaged resource.
                code,_,body = http(port,"GET",route)
                self.assertEqual((code,body),(200,bundle))
                self.assertTrue(dispatch.assets._bundles[bundle_id+".bundle"][0].samefile(original_file))
                # The selected file is removed while Unity is running. Its repaired cache
                # must serve the same content, including ranged downloads.
                original_file.unlink()
                cached_file.write_bytes(bundle)
                code,_,body = http(port,"GET",route,headers={"Range":"bytes=1-3"})
                self.assertEqual((code,body),(206,bundle[1:4]))
                cached_file.write_bytes(b"X"*len(bundle))
                self.assertEqual(http(port,"GET",route)[0],503)
                self.assertEqual(http(port,"GET","/Resources/"+BUILD+"/"+bundle_id+".bundle")[0],404)
            (cache/(PREFIX+"_"+version+".bytes")).write_bytes(b"tampered manifest")
            with self.assertRaisesRegex(ValueError,"manifest digest"):
                Assets(root)

    def test_refuses_changed_and_unlisted_content(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            source=object.__new__(Assets)
            source.root=root
            source.private_copy=False
            source._meta={}
            from threading import Lock
            source.plaza_lock=Lock()
            source.plaza_versions={}
            expected=hashlib.md5(b"test").hexdigest()
            path=root/"bundle"
            name=expected+".bundle"
            source._bundles={name:(path,4,expected)}
            path.write_bytes(b"test")
            with source.open(name) as contents:
                self.assertEqual(contents.read(),b"test")
            path.write_bytes(b"also")
            with self.assertRaises(ValueError):
                source.open(name)
            with self.assertRaises(FileNotFoundError):
                source.open("../../file.txt")

    def test_only_recognizes_previously_issued_private_manifests(self):
        from game_dispatch import _issued_manifest,_stock_patch
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            stock = root / "issued"
            stock.mkdir()
            version = b"2150-01-01-00-00-00"
            name = PREFIX + "_" + version.decode()
            blob = b"test staged content"
            (root / (name + ".bytes")).write_bytes(blob)
            (root / (name + ".hash")).write_text(hashlib.md5(blob).hexdigest())
            self.assertFalse(_issued_manifest(version, root, stock))
            (stock / (name + ".sha256")).write_text(hashlib.sha256(blob).hexdigest())
            self.assertTrue(_issued_manifest(version, root, stock))
            self.assertEqual(_stock_patch(version,root,stock,True),PATCH)
            for patch in (NOVEMBER_PATCH,EVENING_PATCH):
                (stock/(name+".base")).write_text(patch)
                self.assertEqual(_stock_patch(version,root,stock,True),patch)
            (stock/(name+".base")).write_text("unpublished-version")
            with self.assertRaises(ValueError):_stock_patch(version,root,stock,True)
            with self.assertRaises(ValueError):_stock_patch(version,root,stock,False)
            self.assertFalse(_issued_manifest(b"../../alternate", root, stock))
            (root / (name + ".bytes")).write_bytes(b"changed")
            (root / (name + ".hash")).write_text(hashlib.md5(b"changed").hexdigest())
            self.assertFalse(_issued_manifest(version, root, stock))

    def test_issued_calendars_reopen_for_every_stock_edition(self):
        from client_build_catalog import RESOURCE_SERIES, private_package_version
        from game_dispatch import _stock_patch
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            stock = root / "issued"
            stock.mkdir()
            blob = b"issued manifest"
            for series in RESOURCE_SERIES.values():
                for patch in series.patches:
                    for digest in ("0" * 64, "f" * 64):
                        version = private_package_version(digest, patch)
                        name = PREFIX + "_" + version
                        (root / (name + ".bytes")).write_bytes(blob)
                        (root / (name + ".hash")).write_text(hashlib.md5(blob).hexdigest())
                        (stock / (name + ".sha256")).write_text(hashlib.sha256(blob).hexdigest())
                        (stock / (name + ".base")).write_text(patch)
                        self.assertEqual(_stock_patch(version.encode(), root, stock, True, series), patch)
                        (stock / (name + ".sha256")).write_text("0" * 64)
                        with self.assertRaises(ValueError):
                            _stock_patch(version.encode(), root, stock, True, series)

    def test_invalid_private_origin(self):
        for value in ("https://8.8.8.8","http://0.0.0.0","file://localhost","http://127.0.0.1/other","http://test@127.0.0.1"):
            with self.subTest(origin=value), self.assertRaises(ValueError):
                GameDispatch(value,"127.0.0.1",11033)


class MountedClient(unittest.TestCase):
    client_root = None
    @classmethod
    def setUpClass(cls):
        if cls.client_root is None:
            raise unittest.SkipTest("Optional original 1.1.12 client not mounted")
        cls.dispatch=GameDispatch("http://127.0.0.1:18881","127.0.0.1",11033,client_root=cls.client_root)
        # Mounted verification reads both an original and an existing private copy without changing either.
        cls.dispatch.assets.private_copy=False
        from client_build_catalog import RESOURCE_SERIES
        cls.series=RESOURCE_SERIES[cls.dispatch.assets.build]

    def test_validated_source(self):
        source=self.dispatch.assets
        self.assertEqual(source.count, self.series.patches[source.patch].bundle_count)
        self.assertLessEqual(source.from_cache,source.count)
        print(f"Verified source availability and listed lengths: {source.count} active bundles, {source.from_cache} using update-cache copies.",flush=True)

    def test_fixed_stock_release_mirror(self):
        from unittest.mock import patch
        from release_mirror import CODE_BUNDLES, ReleaseMirror

        assets = self.dispatch.assets
        if assets.build != BUILD or assets.patch not in CODE_BUNDLES:
            self.skipTest("This stock mirror supports the verified TapTap releases")
        with assets.open_stock(PREFIX + ".version") as stream:
            if stream.read().strip() != assets.patch.encode("ascii"):
                self.skipTest("This installation is using a derived resource pointer")
        release = assets.patch
        with self.assertRaisesRegex(ValueError, "does not match"):
            ReleaseMirror(self.client_root, next(key for key in CODE_BUNDLES if key != release))
        code, expected = CODE_BUNDLES[release]
        with patch.dict(CODE_BUNDLES, {release: (code, "0" * 64)}), self.assertRaisesRegex(ValueError, "SHA-256"):
            ReleaseMirror(self.client_root, release)
        source = GameDispatch("http://127.0.0.1:18881", "127.0.0.1", 11033,
                              client_root=self.client_root, stock_release=release)
        with listening(source) as port:
            status, _, body = http(port, "POST", "/dispatch/client_hot_update")
            self.assertEqual((status, json.loads(body)["currentVersion"]), (200, BUILD + "_" + release))
            root = f"/Resources/{BUILD}/"
            status, _, data = http(port, "GET", root + code)
            self.assertEqual((status, hashlib.sha256(data).hexdigest()), (200, expected))
            status, _, fragment = http(port, "GET", root + code, headers={"Range": "bytes=0-15"})
            self.assertEqual((status, fragment), (206, data[:16]))
            self.assertEqual(http(port, "HEAD", root + code)[0], 200)
            self.assertEqual(http(port, "GET", root + PREFIX + ".version")[2].strip(), release.encode())
            self.assertEqual(http(port, "GET", root + "unlisted.bundle")[0], 404)

    def test_private_manifest_cache_and_all_theme_prefabs(self):
        if not self.series.edit_plaza:
            self.skipTest("This locale has its own original, read-only plaza data")
        from copy import copy
        from game_dispatch import _stock_patch
        from plaza_assets import KNOWN_BUNDLES,NOVEMBER_THEME_ROWS,_fields
        from realm_plaza import themes
        from test_native_blessing_calendar import inspect_bundle
        original=self.dispatch.assets
        stem=self.series.patches[original.patch][1]
        manifest_name=f"{PREFIX}_{original.patch}.bytes"
        with original.open_stock(stem+".bundle") as src:bundle=src.read()
        with original.open_stock(manifest_name) as src:manifest=src.read()
        raw=inspect_bundle(bundle)
        offset,size=KNOWN_BUNDLES[stem][0]["Scene"]
        rows={}
        for group,start,end in _fields(raw,offset,offset+size):
            if group!=4:continue
            for _,left,right in _fields(raw,start,end):
                row={key:(raw[a:b].decode() if b else a) for key,a,b in _fields(raw,left,right)}
                rows[row[1]]=row[2]
        for key,theme in themes().items():
            native_key=NOVEMBER_THEME_ROWS.get(key,key) if stem in (PATCH_BUNDLES[NOVEMBER_PATCH],PATCH_BUNDLES[EVENING_PATCH]) else key
            self.assertEqual(rows[native_key],theme["asset_path"])
        with TemporaryDirectory() as dir_:
            s=copy(original)
            s.root=Path(dir_).resolve()
            s.stock=s.root/".of-plaza-stock"
            s.private_copy=True
            s.plaza_config=None
            s.plaza_versions={}
            staged=s.root/"ManifestFiles"
            staged.mkdir()
            mf=staged/manifest_name
            bf=staged/(stem+".bundle")
            mf.write_bytes(manifest)
            bf.write_bytes(bundle)
            s._meta={manifest_name:(mf,self.series.patches[s.patch][0])}
            s._bundles={bf.name:(bf,len(bundle),stem)}
            baseline=s.select_plaza({})
            active=s.select_plaza({"theme":55,"activities":[],"arcade":0,"opens_at":"2001-01-01 00:00:00","closes_at":"2099-12-31 23:59:59"})
            for name,content in s.plaza_versions[active].items():
                (staged/name).write_bytes(content)
            mf.unlink()
            bf.unlink()
            self.assertEqual(_stock_patch(active.encode(),staged,s.stock,True,self.series),original.patch)
            with s.open_stock(manifest_name) as src:self.assertEqual(src.read(),manifest)
            with s.open_stock(bf.name) as src:self.assertEqual(src.read(),bundle)
            self.assertEqual(s.select_plaza({}),baseline)


    def test_item_icon_paths_from_stock_package(self):
        from copy import copy
        from plaza_assets import ABYSS_SHEETS, ITEM_ICON_SHEETS, STEAM_BUNDLE, STEAM_NOVEMBER_BUNDLE, _fields, item_icon_replacements
        from hidden_character_assets import _parts, _role_values, text_asset
        from hidden_characters import BODY_DONORS, ROLES, artwork, supports_roster
        from test_native_blessing_calendar import inspect_bundle
        assets = copy(self.dispatch.assets)
        assets.plaza_config = None
        assets.plaza_versions = {}
        digest = self.series.patches[assets.patch].plaza_bundle
        if digest not in ITEM_ICON_SHEETS:
            self.skipTest("No item icon correction for this stock package")
        with assets.open_stock(digest + ".bundle") as file:
            original = inspect_bundle(file.read())
        from realm_event_cycles import stock_activities, stock_arcades, stock_themes
        before_replay = min(series.start for series in (*stock_activities().values(), stock_arcades(), stock_themes()))
        version = assets.select_plaza({}, instant=before_replay)
        self.assertNotEqual(version, assets.patch)
        files = assets.plaza_versions[version]
        updated = inspect_bundle(next(data for name, data in files.items() if name.endswith(".bundle")))
        start, size = ITEM_ICON_SHEETS[digest]
        abyss_sheets = ABYSS_SHEETS[digest]
        untouched = 0
        limit_row = b"\x08\x0b\x12\x13Player_Friend_Count\x1a\x03"
        limit_at = original.index(limit_row) + len(limit_row)
        self.assertEqual((original[limit_at:limit_at+3],updated[limit_at:limit_at+3]),(b"200",b"500"))
        self.assertTrue(supports_roster(version))
        allowed = [(24,8), (limit_at,3), *abyss_sheets]
        for sheet in ("Character", "UI"):
            meta, obj, length, _, _ = text_asset(original, sheet)
            allowed.extend(((meta+8,12), (obj,length)))
        for offset, length in sorted(allowed):
            self.assertEqual(original[untouched:offset],updated[untouched:offset])
            untouched = offset + length
        self.assertEqual(original[untouched:],updated[untouched:len(original)])

        def character_rows(data):
            _, _, _, start, size = text_asset(data, "Character")
            group = next(value for number, value, _ in _parts(data[start:start+size]) if number == 1)
            return {next(_parts(row))[1]: _role_values(row)
                    for number, row, _ in _parts(group) if number == 1}

        old_actors = character_rows(original)
        new_actors = character_rows(updated)
        for key, donor in BODY_DONORS.items():
            self.assertEqual(new_actors[key], old_actors[key] | {
                "is_show": 1, "asset_full_name": old_actors[donor]["asset_full_name"],
            })

        def records(data, span):
            offset, length = span
            group = next((a,b) for f,a,b in _fields(data,offset,offset+length) if f==1)
            return [{n: v if stop is None else data[v:stop] for n,v,stop in _fields(data,a,b)}
                    for field,a,b in _fields(data,*group) if field==1]

        unlocked_dungeons = 144 if digest in (STEAM_BUNDLE, STEAM_NOVEMBER_BUNDLE) else 141
        for span, field, count in zip(abyss_sheets, (2, 7), (unlocked_dungeons, 48)):
            before, after = records(original,span), records(updated,span)
            self.assertEqual(len(before),len(after))
            changed = [(old,new) for old,new in zip(before,after) if old != new]
            self.assertEqual(len(changed),count)
            for old,new in changed:
                self.assertEqual(new,old | {field:0})
                if field == 2:
                    self.assertNotIn(old[1],range(99030001,99030013))
                else:
                    self.assertIn(2,old)  # Scheduled season, with both dates preserved.

        def rows(data, group=1):
            _, _, _, start, size = text_asset(data, "UI")
            left, right = next((a, b) for number, a, b in _fields(data, start, start+size) if number == group)
            return {next(_fields(data, a, b))[1]: tuple(data[i:j] for field, i, j in _fields(data, a, b)
                                                       if field == 2)
                    for field, a, b in _fields(data, left, right) if field == 1}

        manifest = files[f"{PREFIX}_{version}.bytes"]
        from phone_case_assets import ART_ROOT, BUNDLE_NAME, CASE_IDS, icon_path, preview_bundle
        import struct
        art = preview_bundle()
        self.assertEqual(files[hashlib.md5(art).hexdigest()+".bundle"],art)
        self.assertEqual(manifest.count(BUNDLE_NAME),1)
        self.assertEqual(len(CASE_IDS),18)
        art_root = b"assets/development/arts/ui/atlas/cn/resbundle/"
        for case_id in CASE_IDS:
            path = ART_ROOT + icon_path(case_id) + b".png"
            record = bytes(2) + struct.pack("<H", len(path)) + path + bytes(4)
            self.assertIn(record + struct.pack("<I", self.series.patches[assets.patch].bundle_count), manifest)
        folded_paths = manifest.lower()
        expected = rows(original)
        for item, (before, after) in item_icon_replacements(digest).items():
            self.assertEqual(expected[item], before)
            for path in (set(after) - set(before)) - {b""}:
                self.assertIn(art_root + path.lower() + b".png", folded_paths)
            expected[item] = after
        restored = {key: tuple(s.encode() for s in artwork(key, 1)) for key in ROLES}
        self.assertEqual(rows(updated), expected | restored)
        party = rows(original, 2)
        party.update({key: tuple(s.encode() for s in artwork(key, 2)) for key in ROLES})
        self.assertEqual(rows(updated, 2), party)
        self.assertEqual(assets.select_plaza({}, instant=before_replay), version)

    def test_split_portrait_addresses_from_stock_package(self):
        import struct
        from copy import copy
        from types import SimpleNamespace
        from hidden_character_assets import portrait_bundles
        from hidden_characters import PORTRAITS, PORTRAIT_SLOTS
        from plaza_assets import ITEM_ICON_SHEETS
        from sprite_manifest import ART_ROOT

        dispatch = copy(self.dispatch)
        dispatch.assets = copy(self.dispatch.assets)
        dispatch.maintenance = SimpleNamespace(plaza=lambda: {})
        assets = dispatch.assets
        assets.plaza_config = None
        assets.plaza_versions = {}
        if self.series.patches[assets.patch].plaza_bundle not in ITEM_ICON_SHEETS:
            self.skipTest("No restored role art for this stock package")
        bundles = portrait_bundles()
        self.assertEqual(len(bundles), len(PORTRAITS) + 1)
        self.assertEqual(len(bundles[0][3]), len(PORTRAITS) * 2)
        bundle_index = self.series.patches[assets.patch].bundle_count + 1
        published = []
        prefix = f"/Resources/{assets.build}/"
        with listening(dispatch) as port:
            status, _, response = http(port, "POST", "/dispatch/client_hot_update")
            self.assertEqual(status, 200)
            version = json.loads(response)["currentVersion"].split("_")[-1]
            status, _, manifest = http(port, "GET", prefix + f"{PREFIX}_{version}.bytes")
            self.assertEqual(status, 200)
            for offset, (_, _, portraits, paths) in enumerate(bundles):
                digest = hashlib.md5(portraits).hexdigest()
                status, _, payload = http(port, "GET", prefix + digest + ".bundle")
                self.assertEqual((status, payload), (200, portraits))
                self.assertEqual({path.rsplit(b"/", 1)[1] for path in paths},
                                 {b"bar", b"face"} if offset == 0 else
                                 {b"full", b"vertical", b"detail_face", b"detail_art"})
                published.extend(paths)
                for path in paths:
                    full = ART_ROOT + path + b".png"
                    record = bytes(2) + struct.pack("<H", len(full)) + full + bytes(4)
                    self.assertEqual(manifest.count(record), 1)
                    self.assertIn(record + struct.pack("<I", bundle_index + offset), manifest)
        self.assertCountEqual(published, [f"Texture/Role/{actor}/{slot}".encode("ascii")
                                          for actor in PORTRAITS for slot in PORTRAIT_SLOTS])

    def test_zongzi_capsule_native_art_over_http(self):
        from copy import copy
        from struct import pack, unpack_from
        from types import SimpleNamespace
        from client_build_catalog import STEAM_BASE
        from sprite_manifest import ART_ROOT, zongzi_wheel_bundle
        from hidden_character_assets import _parts, portrait_bundles, text_asset
        from test_native_blessing_calendar import inspect_bundle

        dispatch = copy(self.dispatch)
        dispatch.assets = copy(self.dispatch.assets)
        assets = dispatch.assets
        assets.plaza_config = None
        assets.plaza_versions = {}
        dispatch.maintenance = SimpleNamespace(plaza=lambda: {})
        steam = assets.build == STEAM_BASE
        name, crc, expected, paths = zongzi_wheel_bundle()
        digest = hashlib.md5(expected).hexdigest()
        with assets.open_stock(f"{PREFIX}_{assets.patch}.bytes") as stream:
            stock = stream.read()
        self.assertEqual(stock.count(name), int(steam))
        cfg = self.series.patches[assets.patch]
        with assets.open_stock(cfg.plaza_bundle + ".bundle") as stream:
            node = inspect_bundle(stream.read())
        _, _, _, start, size = text_asset(node, "UI")
        group = next(value for field, value, _ in _parts(node[start:start+size]) if field == 33)
        icons = {next(_parts(row))[1]: tuple(value for field, value, _ in _parts(row) if field == 2)
                 for _, row, _ in _parts(group)}
        # Steam ships the Chinese artwork even on editions without the corresponding national activity.
        if not steam:
            self.assertEqual(icons[260514013], paths)
        with listening(dispatch) as port:
            status, _, response = http(port, "POST", "/dispatch/client_hot_update")
            self.assertEqual(status, 200)
            revision = json.loads(response)["currentVersion"].split("_")[-1]
            folder = f"/Resources/{assets.build}/"
            status, _, manifest = http(port, "GET", folder + PREFIX + "_" + revision + ".bytes")
            self.assertEqual(status, 200)
            self.assertEqual(manifest.count(name), 1)
            self.assertIn(name + pack("<IH", crc, 32) + digest.encode(), manifest)
            for path in paths:
                address = ART_ROOT + path + b".png"
                record = bytes(2) + pack("<H", len(address)) + address + bytes(4)
                self.assertEqual(stock.count(record), int(steam))
                self.assertEqual(manifest.count(record), 1)
                index_at = manifest.index(record) + len(record)
                index, = unpack_from("<I", manifest, index_at)
                if steam:
                    self.assertEqual(stock[stock.index(record)+len(record):][:4], pack("<I", index))
                else:
                    self.assertEqual(index, cfg.bundle_count + 1 + len(portrait_bundles()))
            status, _, image = http(port, "GET", folder + digest + ".bundle")
            self.assertEqual(status, 200)
            self.assertEqual(hashlib.sha256(image).hexdigest(), "d5be95fee55b6064c60d5205cd0fa3f5151ab2cda496c7d6ebec13b122b2811f")

    def test_scheduled_plaza_package(self):
        import struct
        import zlib
        import plaza_assets
        from realm_plaza import validate

        plan = validate({"theme": 23, "activities": [4010,5087,260212103,260212104], "arcade": 12003,
                         "opens_at":"2001-01-01 00:00:00", "closes_at":"2099-12-31 23:59:59"})
        class Schedule:
            def plaza(self):
                return plan
        self.dispatch.maintenance = Schedule()
        baseline = self.dispatch.assets.select_plaza({})
        try:
            with listening(self.dispatch) as port:
                root = f"/Resources/{self.series.build}/"
                def package():
                    status,_,body = http(port,"POST","/dispatch/client_hot_update")
                    self.assertEqual(status,200)
                    return json.loads(body)["currentVersion"].split("_")[1]
                version = package()
                stock=self.dispatch.assets.patch
                if not self.series.edit_plaza:
                    self.assertEqual(version,stock)
                    self.assertEqual(http(port,"GET",root+PREFIX+".version")[2].decode(),stock)
                    manifest=http(port,"GET",root+PREFIX+"_"+stock+".bytes")[2]
                    self.assertEqual(hashlib.sha256(manifest).hexdigest(),self.series.patches[stock][0])
                    self.assertFalse(self.dispatch.assets.plaza_versions)
                    return
                self.assertNotEqual(version,stock)
                self.assertEqual(version,http(port,"GET",root+PREFIX+".version")[2].decode())
                fname = root+PREFIX+"_"+version
                manifest = http(port,"GET",fname+".bytes")[2]
                self.assertEqual(hashlib.md5(manifest).hexdigest(),http(port,"GET",fname+".hash")[2].decode())
                p = manifest.index(b"pbstaticconfigure_resbundle_pbstaticconfigure.bundle") + len(b"pbstaticconfigure_resbundle_pbstaticconfigure.bundle")
                bundle_name = manifest[p+6:p+38].decode()
                self.assertNotEqual(bundle_name,self.series.patches[stock][1])
                bundle = http(port,"GET",root+bundle_name+".bundle")[2]
                self.assertEqual(bundle_name,hashlib.md5(bundle).hexdigest())
                self.assertEqual(manifest[p+40:p+48].decode(),struct.pack("<I",zlib.crc32(bundle)).hex())
                self.assertEqual(struct.unpack_from("<Q",manifest,p+48)[0],len(bundle))
                self.assertEqual(http(port,"GET",root+bundle_name+".bundle",headers={"Range":"bytes=3-17"})[2],bundle[3:18])
                plan.clear()
                self.assertEqual(package(),baseline)
                self.assertEqual(http(port,"GET",root+PREFIX+".version")[2].decode(),baseline)
        finally:
            self.dispatch.maintenance = None

    def test_http_reads_real_manifest_and_bundle(self):
        with listening(self.dispatch) as port:
            root=f"/Resources/{self.series.build}/"
            status,_,data=http(port,"POST","/dispatch/client_hot_update")
            cfg=json.loads(data)
            patch=self.dispatch.assets.patch
            self.assertEqual((status,cfg["currentVersion"],cfg["hotOssUrl"]),(200,self.series.build+"_"+patch,"http://127.0.0.1:18881/Resources"))
            self.assertTrue(cfg["status"])
            self.assertEqual((cfg["error_log_level"], cfg["open_error_log"], cfg["isTestServer"]), (2, False, False))
            self.assertEqual(http(port,"GET",root+PREFIX+".version")[2].strip().decode(),patch)
            status,_,manifest=http(port,"GET",root+f"{PREFIX}_{patch}.bytes")
            self.assertEqual(status,200)
            self.assertEqual(hashlib.sha256(manifest).hexdigest(),self.series.patches[patch][0])
            for md5 in ["cb672ef51110a72a0c591b1736c95053",self.series.patches[patch][1]]:
                url=root+md5+".bundle"
                status,header,bundle=http(port,"GET",url)
                self.assertEqual(status,200)
                self.assertEqual(hashlib.md5(bundle).hexdigest(),md5)
                self.assertEqual(http(port,"HEAD",url)[1]["Content-Length"],str(len(bundle)))
                status,header,slice_=http(port,"GET",url+"?t=123",headers={"Range":"bytes=5-13"})
                self.assertEqual((status,slice_,header["Content-Range"]),(206,bundle[5:14],f"bytes 5-13/{len(bundle)}"))
            for leaf in ("../version","%2e%2e%2fversion","../../Other","config.txt", "f"*32+".bundle",""):
                self.assertEqual(http(port,"GET",root+leaf)[0],404)
            self.assertEqual(http(port,"GET","/Resources/unlisted/"+PREFIX+".version")[0],404)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--client-root",type=Path)
    parser.add_argument("--identity-source",type=Path,help="Optional development module directory")
    args,remaining=parser.parse_known_args()
    if args.identity_source:
        sys.path.insert(0,str(args.identity_source.resolve()))
    MountedClient.client_root=args.client_root
    unittest.main(argv=[sys.argv[0],*remaining])
