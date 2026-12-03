"""TapTap resource versions with the verified November 7 InjectFix baseline."""
from contextlib import closing
import hashlib
import http.client
import io
from pathlib import Path
import sqlite3
from threading import Lock
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from client_build_catalog import BUILD, PATCH, TAPTAP_RESOURCES
from config_revision import check
from game_dispatch import Assets, HASH, PREFIX
from release_mirror import CODE_BUNDLES

PLAN = "/private/resource-plan"
PLAN_FIELDS = "X-OF-Resource-Plan"
PLAN_LIMIT = 512
PLAZA_LIMIT = 16384
BASE = "/private/resource-deltas/"
LIMIT = 12 * 1024 * 1024
CONFIG_HASHES = {
    "e49d461782ed9bf3309d2c35662e132a": "0a310f2c16ff86420845e96e53a9a9e5911cd7be04247500bf6c2228c74ac041",
    "4479579c8fb33fb720ec2dadebe34778": "664d0fee3488fe7bd3f411a23922833dc949239ebdf907db97ab8331977e3855",
    "63fd83b3b51cecbc1d604f40f76db609": "b75629a75236df8419eb286682b8032726c06e5dc4adf0e39ca3fd5489d67194",
}
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS resource_deltas (release TEXT PRIMARY KEY, delta BLOB NOT NULL)",
    "CREATE TABLE IF NOT EXISTS resource_selection (id INTEGER PRIMARY KEY CHECK(id=1), release TEXT NOT NULL)",
)


def catalog_files(release):
    if release not in CODE_BUNDLES:
        raise ValueError("未知的 TapTap 热更新版本")
    spec = TAPTAP_RESOURCES.patches[release]
    files = {
        f"{PREFIX}_{release}.bytes": spec.digest,
        spec.plaza_bundle + ".bundle": CONFIG_HASHES[spec.plaza_bundle],
    }
    if release == PATCH:
        code, digest = CODE_BUNDLES[PATCH]
        files[code] = digest
    return files


def validate(release, blob):
    files = catalog_files(release)
    if not isinstance(blob, bytes) or len(blob) > LIMIT:
        raise ValueError("热更新差量包超过大小限制")
    contents = {}
    try:
        with ZipFile(io.BytesIO(blob)) as archive:
            entries = archive.infolist()
            if (len(entries) != len(files) or set(archive.namelist()) != set(files)
                    or sum(e.file_size for e in entries) > LIMIT):
                raise ValueError("热更新清单或差量文件不完整")
            for entry in entries:
                data = archive.read(entry)
                if hashlib.sha256(data).hexdigest() != files[entry.filename]:
                    raise ValueError("资源与原版校验值不一致")
                contents[entry.filename] = data
    except (BadZipFile, RuntimeError, EOFError) as exc:
        raise ValueError("热更新差量包读取失败") from exc
    return contents


def pack(root, release, output):
    """Export only the three original files from the normal installed client layout."""
    folder = root / "launcher_Data" / "yoo" / "DefaultPackage"
    staging = io.BytesIO()
    with ZipFile(staging, "w", ZIP_DEFLATED) as archive:
        for name in catalog_files(release):
            stem = name.split(".")[0]
            candidates = [folder / "ManifestFiles" / name,
                          folder / "CacheFiles" / stem[:2] / stem / "__data",
                          root / "launcher_Data" / "StreamingAssets" / "yoo" / "DefaultPackage" / name,
                          root / ".of-plaza-stock" / name,
                          root / name]
            source = next((p for p in candidates if p.is_file()), None)
            if source is None or source.stat().st_size > LIMIT:
                raise ValueError("缺少原版资源 " + name)
            archive.write(source, name)
    raw = staging.getvalue()
    validate(release, raw)
    with output.open("xb") as stream:
        stream.write(raw)


def read_plan(db):
    row = db.execute("SELECT release FROM resource_selection WHERE id=1").fetchone()
    return {"release": row[0] if row else "auto"}


def active_release(owner):
    with closing(sqlite3.connect(owner.dbfile)) as db:
        release = read_plan(db)["release"]
        ready = db.execute("SELECT 1 FROM resource_deltas WHERE release=?", (PATCH,)).fetchone()
        return (PATCH if release == "auto" else release) if ready else "auto"


def manage(owner, name, data, expected=None):
    with closing(sqlite3.connect(owner.dbfile)) as db, db:
        if name == "resources.catalog":
            present = {r[0] for r in db.execute("SELECT release FROM resource_deltas")}
            return {"versions": [{"release": r, "available": PATCH in present and r in present} for r in CODE_BUNDLES]}
        if name == "resources.get":
            return read_plan(db)
        release = data["release"]
        if name == "resources.import":
            catalog_files(release)
            with Path(data["file"]).open("rb") as stream:
                raw = stream.read(LIMIT + 1)
            validate(release, raw)
            db.execute("INSERT OR IGNORE INTO resource_deltas VALUES (?,?)", (release, raw))
            return {"release": release}
        if name != "resources.set":
            raise ValueError("未知资源操作")
        db.execute("BEGIN IMMEDIATE")
        check(read_plan(db), expected)
        if release != "auto":
            present = {r[0] for r in db.execute("SELECT release FROM resource_deltas WHERE release IN (?,?)", (PATCH, release))}
            if release not in CODE_BUNDLES or not {PATCH, release} <= present:
                raise ValueError("请先导入 11 月 7 日基线及所选资源版本的原版差量包")
        db.execute("INSERT OR REPLACE INTO resource_selection VALUES (1,?)", (release,))
        return read_plan(db)


def delta(owner, release):
    catalog_files(release)
    with closing(sqlite3.connect(owner.dbfile)) as db:
        row = db.execute("SELECT delta FROM resource_deltas WHERE release=?", (release,)).fetchone()
    if not row:
        raise FileNotFoundError(release)
    return row[0]


def remote_read(remote, path, limit, *, headers=None):
    with remote.channels.open(remote.http_port) as channel:
        conn = http.client.HTTPConnection("127.0.0.1", remote.http_port, timeout=30)
        conn.sock = channel
        try:
            conn.request("GET", path, headers={"Connection": "close", **(headers or {})})
            response = conn.getresponse()
            if response.status == 404 and path == PLAN:
                return b'{"release":"auto"}'
            if response.status != 200:
                raise ValueError("无法读取区服热更新资源")
            length = int(response.getheader("Content-Length", "-1"))
            if not 0 <= length <= limit:
                raise ValueError("区服热更新响应大小无效")
            data = response.read(length + 1)
            if len(data) != length:
                raise ValueError("区服热更新下载不完整")
            return data
        finally:
            conn.close()


class ReleaseView(Assets):
    """Serve a verified target's two changed bundles and reuse installed common assets."""

    def __init__(self, base, release, blob, november_baseline=None):
        self.root, self.build, self.patch = base.root, BUILD, release
        self.stock, self.private_copy = base.stock, base.private_copy
        self.baseline_patch = base.baseline_patch
        self.plaza_lock = Lock()
        self.plaza_config, self.plaza_version, self.plaza_versions = None, release, {}
        self.files = validate(release, blob)
        manifest_name = f"{PREFIX}_{release}.bytes"
        manifest = self.files[manifest_name]
        if release != PATCH:
            original = validate(PATCH, november_baseline)
            code, _ = CODE_BUNDLES[PATCH]
            baseline_manifest = original[f"{PREFIX}_{PATCH}.bytes"]
            start, end = code_record(manifest, release)
            old_start, old_end = code_record(baseline_manifest, PATCH)
            manifest = manifest[:start] + baseline_manifest[old_start:old_end] + manifest[end:]
            self.files[manifest_name] = manifest
            self.files[code] = original[code]
        names = {row[1].decode() + ".bundle" for row in HASH.finditer(manifest)}
        shared = names - self.files.keys()
        if len(names) != TAPTAP_RESOURCES.patches[release].bundle_count or not shared <= base._bundles.keys():
            raise ValueError("此客户端缺少当前版本所需的基础资源")
        self._meta = {name: record for name, record in base._meta.items() if BUILD in name}
        self._bundles = {name: base._bundles[name] for name in shared}
        self.files[manifest_name[:-6] + ".hash"] = hashlib.md5(manifest).hexdigest().encode()
        self.files[PREFIX + ".version"] = release.encode()
        if self.private_copy and (release != base.patch or names != base._bundles.keys()):
            # A pinned launch can make YooAsset prune files unique to the installed
            # version. Preserve those before telling the client to change versions.
            prefix = f"{PREFIX}_{base.patch}"
            meta = [prefix + ".bytes", prefix + ".hash"]
            original = []
            for name in [*meta, *sorted(base._bundles.keys() - names)]:
                with base.open_stock(name) as stream:
                    original.append((name, stream.read()))
            base.preserve_stock(original)
            for name in meta:
                base._meta[name] = self.stock / name, base._meta[name][1]

    def open_stock(self, name):
        if name in self.files:
            return io.BytesIO(self.files[name])
        return super().open_stock(name)


def code_record(manifest, release):
    """Return the CRC, digest and size fields of the one standalone code bundle."""
    name = CODE_BUNDLES[release][0][:-7].encode("ascii")
    label = b"assets_resbundle_codepatch_standalone"
    entries = [row for row in HASH.finditer(manifest)
               if row[1] == name and manifest[row.start()-len(label):row.start()] == label]
    if len(entries) != 1:
        raise ValueError("无法验证 InjectFix 资源条目")
    start = entries[0].start(1)
    return start - 6, entries[0].end(2)
