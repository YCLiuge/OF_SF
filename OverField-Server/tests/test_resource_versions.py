"""Cover live resource selection and optional verified historical stock through native HTTP."""
import argparse
from copy import copy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from config_revision import ConfigChanged, revision
from game_dispatch import BUILD, HASH, PATCH, PREFIX, GameDispatch, _stock_patch
from local_identity import LocalIdentity
from realm_maintenance import Maintenance
import realm_resource_versions as versions
from test_game_dispatch import http, listening


class ResourceSelection(unittest.TestCase):
    client_root = None
    delta_dir = None

    def test_unavailable_and_invalid_delta_preserve_selection(self):
        with TemporaryDirectory() as folder:
            state = Path(folder)
            owner = Maintenance(LocalIdentity(state / "identity.sqlite3"))
            release = next(iter(versions.CODE_BUNDLES))
            initial = versions.manage(owner, "resources.get", {})
            self.assertEqual(initial, {"release": "auto"})
            with self.assertRaises(ValueError):
                versions.manage(owner, "resources.set", {"release": release})
            with self.assertRaises(ConfigChanged):
                versions.manage(owner, "resources.set", initial, revision({}))
            for member in ("../unknown", "wrong", "correct-names"):
                source = state / "invalid.zip"
                with ZipFile(source, "w") as archive:
                    names = versions.catalog_files(release) if member == "correct-names" else [member]
                    for name in names:
                        archive.writestr(name, b"wrong content")
                with self.assertRaises(ValueError):
                    versions.manage(owner, "resources.import", {"release": release, "file": source})
            self.assertFalse(any(v["available"] for v in versions.manage(owner, "resources.catalog", {})["versions"]))
            self.assertEqual(initial, versions.manage(owner, "resources.get", {}))

    def test_remote_plan_requests_plaza_only_when_supported(self):
        import socket
        from contextlib import contextmanager
        from types import SimpleNamespace
        from unittest.mock import patch
        from realm_maintenance import SelectedFeed

        class Upstream:
            def resource_release(self):
                return PATCH

            def plaza(self):
                return {"theme": 55, "activities": [], "arcade": 0,
                        "opens_at": "2001-01-01 00:00:00", "closes_at": "2099-12-31 23:59:59"}

        upstream = Upstream()
        dispatch = GameDispatch("http://127.0.0.1:18882", "127.0.0.1", 11033)
        with listening(dispatch, maintenance=upstream) as port:
            opened = []

            @contextmanager
            def channel(target):
                opened.append(target)
                with socket.create_connection(("127.0.0.1", target), timeout=4) as client:
                    yield client

            selected = SelectedFeed(SimpleNamespace(http_port=port, channels=SimpleNamespace(open=channel)))
            self.assertEqual(selected.resource_settings(), (PATCH, upstream.plaza()))
            self.assertEqual(opened, [port])
            # The legacy request still gets the original public response shape.
            self.assertEqual(json.loads(http(port, "GET", versions.PLAN)[2]), {"release": PATCH})

            def old_server(remote, route, limit, *, headers):
                # An older origin ignores the new header. Keep the same connections
                # and the same fallback route without needing a second server code tree.
                return read(remote, route, limit)

            read = versions.remote_read
            opened.clear()
            with patch.object(versions, "remote_read", side_effect=old_server):
                self.assertEqual(selected.resource_settings(), (PATCH, upstream.plaza()))
            self.assertEqual(opened, [port, port])

    def test_native_historical_switch(self):
        if self.client_root is None or self.delta_dir is None:
            self.skipTest("Optional TapTap original and three stock release deltas")
        from realm_maintenance import SelectedFeed
        from types import SimpleNamespace
        import socket
        dispatch = GameDispatch("http://127.0.0.1:18881", "127.0.0.1", 11033, client_root=self.client_root)
        dispatch.assets.private_copy = False
        with TemporaryDirectory() as folder, listening(dispatch) as port:
            owner = Maintenance(LocalIdentity(Path(folder) / "identity.sqlite3"))
            # Route through the same remote reader as the TLS/SSH player bridge.
            upstream = GameDispatch("http://127.0.0.1:18882", "127.0.0.1", 11033)
            with listening(upstream, maintenance=owner) as remote_port:
                selected = SelectedFeed(SimpleNamespace(http_port=remote_port, channels=SimpleNamespace(
                    open=lambda remote: socket.create_connection(("127.0.0.1", remote)))))
                dispatch.maintenance = selected
                urls = []
                for release in versions.CODE_BUNDLES:
                    source = Path(folder) / (release + ".zip")
                    versions.pack(self.delta_dir, release, source)
                    versions.manage(owner, "resources.import", {"release": release, "file": source})
                    versions.manage(owner, "resources.set", {"release": release})
                    status, _, raw = http(port, "POST", "/dispatch/client_hot_update")
                    self.assertEqual(status, 200, raw)
                    plan = json.loads(raw)
                    pointer = plan["currentVersion"].split("_")[1]
                    base = plan["hotOssUrl"].partition("/Resources")[2]
                    base = f"/Resources{base}/{BUILD}/"
                    self.assertIn(release, base)
                    self.assertEqual(http(port, "GET", base + PREFIX + ".version")[2], pointer.encode())
                    from phone_case_assets import BUNDLE_NAME, BUNDLE_SHA, preview_bundle
                    manifest = http(port, "GET", base + PREFIX + "_" + pointer + ".bytes")[2]
                    self.assertIn(BUNDLE_NAME, manifest)
                    preview_name = hashlib.md5(preview_bundle()).hexdigest() + ".bundle"
                    previews = http(port, "GET", base + preview_name)[2]
                    self.assertEqual(hashlib.sha256(previews).hexdigest(), BUNDLE_SHA)
                    code, digest = versions.CODE_BUNDLES[PATCH]
                    self.assertEqual(hashlib.sha256(http(port, "GET", base + code)[2]).hexdigest(), digest)
                    original = versions.CODE_BUNDLES[release][0]
                    if original != code:
                        self.assertEqual(http(port, "GET", base + original)[0], 404)
                    urls.append((base, pointer))
                versions.manage(owner, "resources.set", {"release": "auto"})
                raw = http(port, "POST", "/dispatch/client_hot_update")[2]
                self.assertTrue(json.loads(raw)["hotOssUrl"].endswith("/pinned/" + PATCH))
                for base, pointer in urls:
                    status, _, data = http(port, "GET", base + PREFIX + "_" + pointer + ".bytes")
                    self.assertEqual(status, 200)
                    self.assertIn(pointer.encode(), data)
                    self.assertIn(code[:-7].encode(), data)
                    for leaf, _ in versions.CODE_BUNDLES.values():
                        if leaf != code:
                            self.assertNotIn(leaf[:-7].encode(), data)

                # A client restart can happen after its native cache has pruned the
                # previous patch. The generated mount receipt retains that baseline.
                mounted = dispatch.assets
                stock = copy(mounted)
                stock.root = Path(folder).resolve()
                stock.stock = stock.root / "stock"
                stock.private_copy = True
                stock._meta = mounted._meta.copy()
                stock._bundles = mounted._bundles.copy()
                release = next(r for r in versions.CODE_BUNDLES if r != stock.patch)
                target = (self.delta_dir / f"{PREFIX}_{release}.bytes").read_bytes()
                names = {row[1].decode() + ".bundle" for row in HASH.finditer(target)}
                names.discard(versions.CODE_BUNDLES[release][0])
                names.add(code)
                original = f"{PREFIX}_{stock.patch}"
                for name in (original + ".bytes", original + ".hash", *sorted(stock._bundles.keys() - names)):
                    target = stock.root / name
                    with mounted.open_stock(name) as stream:
                        target.write_bytes(stream.read())
                    entries = stock._meta if name in stock._meta else stock._bundles
                    entries[name] = (target, *entries[name][1:])
                pinned = versions.ReleaseView(stock, release, owner.resource_delta(release), owner.resource_delta(PATCH))
                version = pinned.select_plaza({})
                issued = pinned.plaza_versions[version]
                for name, data in issued.items():
                    if name.endswith((".bytes", ".hash")):
                        (stock.root / name).write_bytes(data)
                self.assertEqual(_stock_patch(version.encode(), stock.root, stock.stock, True), stock.patch)
                self.assertEqual((stock.stock / (original + ".bytes")).read_bytes(),
                                 (self.delta_dir / (original + ".bytes")).read_bytes())



if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--client-root", type=Path)
    parser.add_argument("--delta-dir", type=Path)
    args, rest = parser.parse_known_args()
    ResourceSelection.client_root = args.client_root
    ResourceSelection.delta_dir = args.delta_dir
    unittest.main(argv=[sys.argv[0], *rest])
