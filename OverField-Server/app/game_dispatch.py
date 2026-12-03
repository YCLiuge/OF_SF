"""1.1.12 public game discovery and a read-only, allowlisted local YooAsset mirror."""
import hashlib
import io
from threading import Lock
import ipaddress
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time
from urllib.parse import urlsplit
from channel_policy import for_build
from local_picker import LABEL as PICKER_LABEL, LocalPicker


from client_build_catalog import BUILD, PATCH, NOVEMBER_PATCH, EVENING_PATCH, TAPTAP_RESOURCES, RESOURCE_SERIES, source_edition

PATCH_BUNDLES = {version: data.plaza_bundle for version, data in TAPTAP_RESOURCES.patches.items()}
MANIFEST_SHA = {BUILD: TAPTAP_RESOURCES.base_digest, **{v: data.digest for v, data in TAPTAP_RESOURCES.patches.items()}}
VERSION = BUILD + "_" + PATCH
PREFIX = "PackageManifest_DefaultPackage"
PACKAGE = "DefaultPackage"
ROUTES = {"/dispatch/get_login_url_list", "/dispatch/client_hot_update", "/dispatch/region_info",
          "/dispatch/get_notice_list", "/dispatch/get_notice_url_list"}
HASH = re.compile(rb"\.bundle.{4}\x20\x00([a-f0-9]{32})\x08\x00[a-f0-9]{8}(.{8})", re.S)
CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _local_address(value):
    ip = ipaddress.ip_address(value)
    return (ip.is_loopback or ip.is_private or ip in CGNAT) and not (
        ip.is_unspecified or ip.is_multicast or ip.is_reserved and not ip.is_loopback
    )


def _origin(value):
    url = urlsplit(value)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.password is not None or url.path not in {"", "/"} or url.query or url.fragment
            or any(ord(c) < 33 or c in "\\;," for c in value)):
        raise ValueError("The game dispatch URL must be a dedicated private HTTP(S) origin")
    port = url.port
    addresses = {r[4][0] for r in socket.getaddrinfo(url.hostname, port or (443 if url.scheme == "https" else 80),
                                                       type=socket.SOCK_STREAM)}
    if not addresses or not all(_local_address(a) for a in addresses):
        raise ValueError("Advertise a loopback or private-network dispatch address")
    return f"{url.scheme}://{url.netloc}"


def _hash(path, algorithm):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def _issued_manifest(version, manifests, stock):
    if not re.fullmatch(rb"[0-9]{4}(?:-[0-9]{2}){5}", version):
        return False
    stamp = version.decode("ascii")
    # Previously issued calendars used years 2000–4999. New calendars partition
    # their four-digit years by source edition, including the later Steam ranges.
    if not 2000 <= int(stamp[:4]) < 5000 and source_edition(stamp) == stamp:
        return False
    name = f"{PREFIX}_{stamp}"
    try:
        expected = (stock / (name + ".sha256")).read_bytes().strip()
        if not re.fullmatch(rb"[0-9a-f]{64}", expected):
            return False
        blob = (manifests / (name + ".bytes")).read_bytes()
        return (hashlib.sha256(blob).hexdigest().encode() == expected
                and (manifests / (name + ".hash")).read_bytes().strip() == hashlib.md5(blob).hexdigest().encode())
    except FileNotFoundError:
        return False


def _stock_patch(installed,manifests,stock,private_copy,series=TAPTAP_RESOURCES):
    allowed={v.encode():v for v in series.patches}
    if installed in allowed:return allowed[installed]
    if private_copy and _issued_manifest(installed,manifests,stock):
        receipt=stock/(PREFIX+"_"+installed.decode("ascii")+".base")
        # Existing issued packages predate the receipt and used the November 7 manifest.
        base=receipt.read_bytes().strip() if receipt.exists() else (PATCH.encode() if series.build==BUILD else b"")
        if base in allowed:return allowed[base]
    raise ValueError("The expected active resource patch is unavailable")


def _directory_entries(path):
    """Index the installed Windows directory, retaining its cached file metadata."""
    try:
        with os.scandir(path) as entries:
            return {entry.name.lower(): entry for entry in entries}
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except PermissionError:
        # A Windows ACL can allow a known file to be read without listing its directory.
        return None


class Assets:
    """Expose the original installed client files required by this specific active manifest."""

    def __init__(self, client_root):
        self.root = Path(client_root).resolve(strict=True)
        data = self.root / "launcher_Data"
        streaming = data / "StreamingAssets" / "yoo" / PACKAGE
        cache = data / "yoo" / PACKAGE
        self.build = (self.root / "version").read_text(encoding="ascii").strip()
        series = RESOURCE_SERIES.get(self.build)
        if series is None:
            raise ValueError("Unexpected client build")
        self._meta = {}
        self.plaza_lock = Lock()
        self.plaza_config = None
        self.plaza_versions = {}
        self.stock = self.root / ".of-plaza-stock"
        self.private_copy = (self.root / ".of-private-client.json").is_file()
        version_file = cache / "ManifestFiles" / (PREFIX + ".version")
        # Before its first update, the Steam build has only its packaged manifest.
        if not version_file.exists() and self.build in series.patches:
            version_file = streaming / (PREFIX + ".version")
        installed = version_file.read_bytes().strip()
        self.patch=_stock_patch(installed,version_file.parent,self.stock,self.private_copy,series)
        self.baseline_patch = self.patch
        digests = {self.build: series.base_digest, self.patch: series.patches[self.patch].digest}
        self.plaza_version=self.patch
        self._meta[version_file.name] = (version_file, _hash(version_file, "sha256"))
        active = None
        manifests = dict.fromkeys(((self.build, streaming), (self.patch, version_file.parent)))
        for version, base in manifests:
            manifest = base / f"{PREFIX}_{version}.bytes"
            if not manifest.exists() and version == self.patch and self.private_copy:
                manifest = self.stock / manifest.name
            checksum = manifest.with_suffix(".hash")
            blob = manifest.read_bytes()
            if hashlib.sha256(blob).hexdigest() != digests[version]:
                raise ValueError("Unexpected original manifest digest")
            if checksum.read_bytes().strip() != hashlib.md5(blob).hexdigest().encode():
                raise ValueError("Original manifest hash file mismatch")
            self._meta[manifest.name] = (manifest, digests[version])
            self._meta[checksum.name] = (checksum, _hash(checksum, "sha256"))
            if version == self.patch:
                active = blob
        self._bundles = {}
        missing = 0
        cached_count = 0
        entries = list(HASH.finditer(active))
        if len(entries) != series.patches[self.patch].bundle_count or len({e[1] for e in entries}) != len(entries):
            raise ValueError("Unexpected 1.1.12 manifest file table")
        # On Windows, DirEntry.stat() reuses the metadata from directory
        # enumeration for ordinary files. Most bundles are absent from CacheFiles.
        # Avoid thousands of negative lookups while keeping normal stat probes on POSIX.
        packaged_files = _directory_entries(streaming) if os.name == "nt" else None
        cached_buckets = {}
        cache_files = cache / "CacheFiles"
        for match in entries:
            name = match[1].decode("ascii")
            length, = struct.unpack("<Q", match[2])
            leaf = name + ".bundle"
            bucket = name[:2]
            patch = cache_files / bucket / name / "__data"
            packaged = streaming / leaf
            candidates = []
            if packaged_files is None:
                candidates.extend(((patch, None), (packaged, None)))
            else:
                if bucket not in cached_buckets:
                    cached_buckets[bucket] = _directory_entries(cache_files / bucket)
                cached_files = cached_buckets[bucket]
                if cached_files is None or name in cached_files:
                    candidates.append((patch, None))
                entry = packaged_files.get(leaf)
                if entry is not None:
                    candidates.append((packaged, entry))
            if self.private_copy:
                candidates.append((self.stock / leaf, None))
            for path, entry in candidates:
                try:
                    # Preserve Path.stat() for differently-cased names on Windows
                    # directories configured for case-sensitive lookup.
                    info = entry.stat() if entry is not None and entry.name == leaf else path.stat()
                    found = info.st_size == length and stat.S_ISREG(info.st_mode)
                except (FileNotFoundError, NotADirectoryError):
                    found = False
                if found:
                    self._bundles[leaf] = (path, length, name)
                    cached_count += int(path == patch)
                    break
            else:
                missing += 1
        if missing:
            raise ValueError(f"Missing or wrong-sized active resource bundles: {missing} of {len(entries)}")
        self.count = len(self._bundles)
        self.from_cache = cached_count

    def preserve_stock(self, files):
        import tempfile
        self.stock.mkdir(exist_ok=True)
        if self.stock.resolve().parent != self.root:
            raise ValueError("Invalid private stage backup directory")
        for name, content in files:
            target = self.stock / name
            if target.is_file() and _hash(target, "sha256") == hashlib.sha256(content).hexdigest():
                continue
            with tempfile.NamedTemporaryFile(dir=self.stock, delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content)
            try:
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)

    def select_plaza(self, config, *, instant=None):
        import plaza_assets
        from realm_blessings import validate_plan
        from realm_event_cycles import CN, client_dates, permanent_wheels, stamp
        from datetime import datetime
        series = RESOURCE_SERIES[getattr(self, "build", BUILD)]
        stock_bundle = series.patches[self.patch].plaza_bundle
        if not series.edit_plaza:
            if stock_bundle not in plaza_assets.ITEM_ICON_SHEETS:
                return self.patch
            if config and config.get("activity_mode") == "permanent":
                from realm_permanent_events import entrances, STEAM_SHARED
                instant = instant or datetime.now(CN)
                settings = validate_plan(config, active_only=True, instant=instant)
                preferred = tuple(settings.get("activities", ())) + tuple(settings.get("preferred_events", ()))
                windows = entrances(instant.astimezone(CN).date(), preferred)
                config = {"activity_mode":"permanent","permanent_activities":{i:windows[i] for i in STEAM_SHARED}}
            else:
                config = {}
        else:
            instant = instant or datetime.now(CN)
            config = validate_plan(config, active_only=True, instant=instant)
            config["permanent_wheels"] = permanent_wheels()
            config["permanent_recruit"] = True
            activity_dates, theme_dates, arcade_dates = client_dates(instant)
            if config.get("activity_mode") == "permanent":
                from realm_permanent_events import current_arcade, entrances
                selected = tuple(config.get("activities", ())) + tuple(config.pop("preferred_events", ()))
                arcade = config["arcade"] if "arcade" in config else current_arcade(instant)
                config["permanent_activities"] = entrances(instant.astimezone(CN).date(), selected, arcade)
            now = stamp(instant)
            if activity_dates:
                config["rotation_activities"] = activity_dates
                festival = next((activity_dates[aid] for aid in (260326150, 260815150) if
                                 aid in activity_dates and activity_dates[aid][0] <= now <= activity_dates[aid][1]), None)
                if festival:
                    config["rotation_festival"] = festival
            if "theme" not in config:
                if theme_dates:
                    config["rotation_themes"] = plaza_assets.rotating_themes(theme_dates, now, stock_bundle)
                if arcade_dates:
                    config["rotation_arcades"] = arcade_dates
        with self.plaza_lock:
            if config == self.plaza_config:
                return self.plaza_version
            icon_sheets = getattr(plaza_assets, "ITEM_ICON_SHEETS", ())
            abyss_sheets = getattr(plaza_assets, "ABYSS_SHEETS", ())
            edit_plaza = bool(config or stock_bundle in icon_sheets or stock_bundle in abyss_sheets)
            try:
                import combat_audio_assets
            except ModuleNotFoundError as error:
                if error.name != "combat_audio_assets":
                    raise
                combat_audio_assets = None  # Older server source trees lack the audio correction.
            audio = (combat_audio_assets is not None and self.private_copy
                     and getattr(self, "build", BUILD) == combat_audio_assets.BUILD
                     and self.patch == combat_audio_assets.PATCH)
            if edit_plaza or audio:
                manifest_name = PREFIX + "_" + self.patch + ".bytes"
                bundle_name = stock_bundle + ".bundle"
                with self.open_stock(manifest_name) as src:
                    manifest = src.read()
                with self.open_stock(bundle_name) as src:
                    bundle = src.read()
                version, files = self.patch, {}
                if edit_plaza:
                    version, files = plaza_assets.build(manifest, bundle, config, self.patch, PREFIX)
                if audio:
                    version, files = combat_audio_assets.apply(manifest, version, files, self.open_stock, PREFIX)
                if not files:
                    self.plaza_config, self.plaza_version = config, self.patch
                    return self.patch
                if self.private_copy:
                    # YooAsset may prune unreferenced cached assets. Preserve the three
                    # stock inputs needed for switching calendars and returning to automatic mode.
                    issued = f"{PREFIX}_{version}"
                    receipt = hashlib.sha256(files[issued + ".bytes"]).hexdigest().encode()
                    self.preserve_stock(((manifest_name, manifest), (manifest_name[:-6]+".hash", hashlib.md5(manifest).hexdigest().encode()),
                                         (bundle_name, bundle), (issued+".base", self.baseline_patch.encode()), (issued+".sha256", receipt)))
                    # Continue serving the verified baseline even if a running player prunes its old cache.
                    self._meta[manifest_name] = (self.stock / manifest_name, series.patches[self.patch].digest)
                    hash_name = manifest_name[:-6] + ".hash"
                    self._meta[hash_name] = (self.stock / hash_name, _hash(self.stock / hash_name,"sha256"))
                    self._bundles[bundle_name] = (self.stock / bundle_name, len(bundle), stock_bundle)
                # Publish complete files together. Downloads can keep reading the previous
                # snapshots while the next calendar and its bundles are being built.
                versions = self.plaza_versions.copy()
                versions[version] = files
                if len(versions) > 2:
                    del versions[next(iter(versions))]
                self.plaza_versions = versions
            else:
                version = self.patch
            self.plaza_version = version
            self.plaza_config = config
            return version

    def open(self, leaf):
        if leaf == PREFIX + ".version":
            return io.BytesIO(self.plaza_version.encode())
        for files in self.plaza_versions.values():
            if leaf in files:
                return io.BytesIO(files[leaf])
        return self.open_stock(leaf)

    def open_stock(self, leaf):
        """Open only original manifest/version metadata or an active digest-named resource."""
        if leaf in self._meta:
            path, expected = self._meta[leaf]
            return self._verified_stream(path, expected, "sha256", None)
        if leaf not in self._bundles:
            raise FileNotFoundError(leaf)
        primary, size, digest = self._bundles[leaf]
        try:
            return self._verified_stream(primary, digest, "md5", size)
        except (OSError, ValueError):
            # The running Unity player can prune its cache after the mirror has mounted it.
            # Either local copy must satisfy the active manifest before any bytes are served.
            data = self.root / "launcher_Data"
            candidates = (
                data / "StreamingAssets" / "yoo" / PACKAGE / leaf,
                data / "yoo" / PACKAGE / "CacheFiles" / digest[:2] / digest / "__data",
            )
            if self.private_copy:
                candidates += (self.stock / leaf,)
            for alternate in candidates:
                if alternate == primary:
                    continue
                try:
                    stream = self._verified_stream(alternate, digest, "md5", size)
                except (OSError, ValueError):
                    continue
                self._bundles[leaf] = (alternate, size, digest)
                return stream
            raise

    def _verified_stream(self, path, expected, algorithm, size):
        if not path.resolve(strict=True).is_relative_to(self.root):
            raise ValueError("Resource escapes client root")
        stream = path.open("rb")
        try:
            if size is not None and os.fstat(stream.fileno()).st_size != size:
                raise ValueError("Unexpected resource length")
            if hashlib.file_digest(stream, algorithm).hexdigest() != expected:
                raise ValueError("Resource content no longer matches the manifest")
            stream.seek(0)
            return stream
        except BaseException:
            stream.close()
            raise


class GameDispatch:
    def __init__(self, dispatch_url, game_host, game_port, *, client_root=None, region_name="本地区服", stock_release=None):
        self.origin = _origin(dispatch_url)
        if not isinstance(game_host,str) or not game_host or any(c.isspace() or c in "/\\?#@" for c in game_host):
            raise ValueError("Supply a private server gameplay hostname or IP")
        if game_host in ("0.0.0.0","::") or not 1 <= game_port <= 65535:
            raise ValueError("Supply the actual advertised gameplay endpoint")
        if not region_name or len(region_name) > 64 or any(ord(c)<32 for c in region_name):
            raise ValueError("Invalid region name")
        self.game_host, self.game_port = game_host, game_port
        self.region_name = region_name
        if stock_release is not None:
            from release_mirror import ReleaseMirror
            self.assets = ReleaseMirror(client_root, stock_release)
        else:
            self.assets = None if client_root is None else Assets(client_root)
        self.picker = LocalPicker.configured(client_root,self.origin)
        self.maintenance = None
        self.release_views = {}
        self.release_lock = Lock()

    def resource_view(self, release):
        from realm_resource_versions import CODE_BUNDLES, ReleaseView
        if release not in CODE_BUNDLES:
            raise ValueError("区服指定的热更新版本不适用于此客户端")
        cached = self.release_views.get(release)
        if cached is not None:
            return cached
        with self.release_lock:
            if release not in self.release_views:
                code = self.maintenance.resource_delta(PATCH) if release != PATCH else None
                self.release_views[release] = ReleaseView(self.assets, release, self.maintenance.resource_delta(release), code)
            return self.release_views[release]

    def response(self, route):
        if route == "/dispatch/get_notice_url_list":
            return 200, {"data": []}
        if route == "/dispatch/get_notice_list":
            from realm_maintenance import native_notices
            import http.client, sqlite3
            try:
                rows=native_notices(self.maintenance.feed(),self.origin) if self.maintenance else []
            except (KeyError,TypeError,ValueError,OSError,sqlite3.Error,http.client.HTTPException):
                rows=[]
            return 200, {"data": rows, "serverTime": time.time_ns() // 1_000_000}
        build = getattr(self.assets, "build", BUILD)
        channel = for_build(build)
        if route == "/dispatch/get_login_url_list":
            # TapTap uses the dispatch URL list; Bilibili follows its own channel
            # launch path with an empty list. Steam expects an empty response body.
            mode = channel.login_url_mode if channel else ("tap" if build == BUILD else "empty_list")
            if mode == "empty":
                return 200, None
            if mode == "empty_list":
                return 200, {"LoginUrlList": []}
            return 200, {"LoginUrlList": [{"loginUrl": self.origin, "name": self.region_name}]}
        assets = self.assets
        resource_url = self.origin + "/Resources"
        version = build+"_"+getattr(assets,"plaza_version",PATCH)
        if route in ("/dispatch/region_info", "/dispatch/client_hot_update") and self.assets and self.maintenance:
            if hasattr(self.maintenance, "plaza") and hasattr(self.assets, "select_plaza"):
                import http.client, sqlite3
                try:
                    plan = None
                    if build == BUILD and hasattr(self.maintenance, "resource_release") and isinstance(assets, Assets):
                        if hasattr(self.maintenance, "resource_settings"):
                            release, plan = self.maintenance.resource_settings()
                        else:
                            release = self.maintenance.resource_release()
                        if release != "auto":
                            assets = self.resource_view(release)
                            resource_url += "/pinned/" + release
                    if plan is None:
                        plan = self.maintenance.plaza()
                    version = build + "_" + assets.select_plaza(plan)
                except (OSError, ValueError, sqlite3.Error, http.client.HTTPException):
                    return 503, {"status": False, "message": "Private resource plan unavailable"}
        if route == "/dispatch/region_info":
            return 200, {"status": True, "message": "success", "gate_tcp_ip": self.game_host,
                         "gate_tcp_port": self.game_port, "is_server_open": True, "text": "",
                         "client_log_tcp_ip": "", "client_log_tcp_port": 0, "currentVersion": version,
                         "photo_share_cdn_url": self.origin + "/private-game/photos"}
        if route == "/dispatch/client_hot_update":
            if self.assets is None:
                return 503, {"status": False, "message": "1.1.12 client assets are not mounted on this server"}
            steam = bool(channel and channel.steam)
            return 200, {"status": True, "message": "success", "hotOssUrl": resource_url,
                         "currentVersion": version, "server": "private", "server_id": "10001",
                         "ssAppId": "00000000000000000000000000000000" if steam else "",
                         "ssServerUrl": self.origin if steam else "",
                         "open_gm": False, "open_error_log": False,
                         "open_netConnecting_log": False, "ipAddress": "", "payUrl": "",
                         "isTestServer": False, "error_log_level": 2, "open_cs": False,
                         "serverTime": time.time_ns() // 1_000_000}
        raise KeyError(route)


def _send(handler, status, response):
    """Reply to discovery routes; None means the stock Steam empty body."""
    if response is not None:
        handler._reply(status, response)
        return
    handler.send_response(status)
    handler.send_header("Content-Length", "0")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True


def _resource(handler, dispatch, route):
    assets = dispatch.assets
    prefix = "/Resources/"
    if route.startswith(prefix + "pinned/"):
        release = route[len(prefix + "pinned/"):].partition("/")[0]
        assets = dispatch.release_views.get(release)
        prefix += "pinned/" + release + "/"
    prefix += getattr(assets, "build", BUILD) + "/"
    name = route[len(prefix):] if route.startswith(prefix) else ""
    if not name or "/" in name or "\\" in name or assets is None:
        handler._reply(404, {"error": "resource not found"})
        return
    try:
        stream = assets.open(name)
    except FileNotFoundError:
        handler._reply(404, {"error": "resource not found"})
        return
    except (OSError, ValueError):
        handler._reply(503, {"error": "original resource unavailable or changed"})
        return
    with stream:
        size = stream.seek(0, 2)
        first, last, status = 0, size - 1, 200
        ranges = handler.headers.get_all("Range") or []
        if ranges:
            m = re.fullmatch(r"bytes=([0-9]{1,19})-([0-9]{0,19})", ranges[0])
            if len(ranges) != 1 or m is None:
                handler._reply(416, {"error":"unsupported range"})
                return
            first = int(m[1])
            last = min(int(m[2]),size-1) if m[2] else size-1
            if not 0 <= first <= last < size:
                handler._reply(416, {"error":"range outside resource"})
                return
            status = 206
        handler.send_response(status)
        handler.send_header("Content-Type","application/octet-stream")
        handler.send_header("Content-Length",str(last-first+1))
        handler.send_header("Accept-Ranges","bytes")
        if status == 206:
            handler.send_header("Content-Range",f"bytes {first}-{last}/{size}")
        handler.send_header("Connection","close")
        handler.end_headers()
        handler.close_connection = True
        if handler.command == "HEAD":
            return
        stream.seek(first)
        remaining = last-first+1
        while remaining:
            block = stream.read(min(remaining,256*1024))
            if not block:
                raise IOError("resource changed during delivery")
            handler.wfile.write(block)
            remaining -= len(block)


def handle_game_dispatch(handler):
    """Call after ProfileHandler._accept() before reading any body. False means no matching route."""
    dispatch = getattr(handler.server,"game_dispatch",None)
    if dispatch is None:
        return False
    route = handler.path.partition("?")[0]
    # The retail 1.1.12 configuration uses this optional loopback mount.
    # Only public bootstrap routes are matched below, never player sessions.
    if route.startswith("/private-game/"):
        route = route[len("/private-game"):]
    picker = dispatch.picker
    if picker and route.startswith(picker.prefix + "/"):
        handler.close_connection = True
        suffix = route[len(picker.prefix):]
        if not picker.local_client(handler):
            handler._reply(403, {"error":"local player required"})
        elif handler.command != "POST" or suffix not in ROUTES:
            handler._reply(405, {"error":"unsupported address-editor operation"})
        else:
            # Retail confirms a selection by fetching its update plan. Keep that plan
            # valid so closing the editor leaves the current private realm playable.
            if suffix=="/dispatch/client_hot_update":
                try:
                    picker.enter(handler.connection)
                except OSError:
                    pass
            status, response = dispatch.response(suffix)
            _send(handler,status,response)
        return True
    if route not in ROUTES and not route.startswith("/Resources/"):
        return False
    handler.close_connection = True
    if any(key in handler.headers for key in ("Authorization","Proxy-Authorization","Cookie")):
        handler._reply(403, {"error":"credentials are not accepted by public game discovery"})
        return True
    if handler.command == "POST" and route in ROUTES:
        # The response is server-wide. Don't parse, log, echo, or persist request bodies.
        status, response = dispatch.response(route)
        if route == "/dispatch/get_login_url_list" and picker and picker.local_client(handler):
            if picker.preselected:
                # The PC launcher already selected and configured FinalLoginServer. An empty list
                # continues on that origin. Every nonempty list opens Unity's name + URL debug menu.
                response = {"LoginUrlList": []}
            elif response is not None:
                response["LoginUrlList"].append({"loginUrl":dispatch.origin + picker.prefix,"name":PICKER_LABEL})
        _send(handler,status,response)
    elif handler.command in ("GET","HEAD") and route.startswith("/Resources/"):
        _resource(handler,dispatch,route)
    else:
        handler._reply(405, {"error":"method not allowed"})
    return True

