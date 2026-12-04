"""Check real PC axe sound prefabs and their served YooAsset bundle records."""
import argparse
from copy import copy
from datetime import datetime
import hashlib
import io
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
import zlib

from check_axe_assets import bundle_table

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OverField-Server" / "app"))

from client_build_catalog import BUILD, PATCH, RESOURCE_SERIES, TAPTAP_RESOURCES, source_edition
from combat_audio_assets import apply
from game_dispatch import Assets, HASH, PREFIX, _stock_patch
from plaza_assets import _lz4

ORDINARY = {2020100, 2020101, 2020102}
CURVED = {2020300, 2020301, 2020302, 2020303}
CONTROLS = {2020103, 2020110, 2020111, 2020112, 2020113, 2020280,
            2020310, 2020311, 2020312, 2021100, 2021101, 2021102}
SWING_CLIP = 434580211663616972
GAIN = 0.45


def expect(condition, message):
    if not condition:
        raise ValueError(message)


def read(open_asset, name):
    with open_asset(name) as stream:
        return stream.read()


def bundle_data(blob):
    offset = blob.index(b"\0", blob.index(b"\0", 12) + 1) + 1
    length, packed_info_size, info_size, flags = struct.unpack_from(">QIII", blob, offset)
    expect(length == len(blob) and flags in (0x240, 0x243), "Unknown UnityFS layout")
    offset = (offset + 20 + 15) & ~15
    info = blob[offset:offset + packed_info_size]
    if flags & 63:
        info = _lz4(info, info_size)
    expect(len(info) == info_size, "Wrong UnityFS block info length")
    offset = (offset + packed_info_size + 15) & ~15
    count, = struct.unpack_from(">I", info, 16)
    blocks = []
    for number in range(count):
        size, compressed_size, mode = struct.unpack_from(">IIH", info, 20 + 10 * number)
        block = blob[offset:offset + compressed_size]
        offset += compressed_size
        mode &= 63
        expect(mode in (0, 2, 3), "Unknown UnityFS block mode")
        blocks.append(bytes(_lz4(block, size) if mode else block))
        expect(len(blocks[-1]) == size, "Wrong decoded UnityFS block size")
    expect(offset == length, "Wrong UnityFS block end")
    return b"".join(blocks)


def verify_record(manifest, row, blob):
    expect(hashlib.md5(blob).hexdigest() == row.digest and len(blob) == row.size,
           f"{row.name}: digest or length mismatch")
    matches = [match for match in HASH.finditer(manifest) if match[1].decode("ascii") == row.digest]
    expect(len(matches) == 1, f"{row.name}: expected one manifest entry")
    offset = matches[0].start(1)
    data = bundle_data(blob)
    expect(struct.unpack_from("<I", manifest, offset - 6)[0] == zlib.crc32(data),
           f"{row.name}: UnityFS CRC mismatch")
    file_crc = bytes.fromhex(manifest[offset + 34:offset + 42].decode("ascii"))
    expect(file_crc == struct.pack("<I", zlib.crc32(blob)), f"{row.name}: file CRC mismatch")
    return data


def objects(blob):
    import UnityPy

    return {(asset.name, obj.path_id): obj for asset in UnityPy.load(blob).assets
            for obj in asset.objects.values()}


def release_phase(items):
    result = []
    for key, item in items.items():
        if item.type.name != "MonoBehaviour":
            continue
        tree = item.read_typetree()
        if "使用音效" not in tree:
            continue
        game_object = item.assets_file.objects[tree["m_GameObject"]["m_PathID"]]
        if game_object.read_typetree()["m_Name"] == "释放":
            result.append((key, tree))
    expect(len(result) == 1, "Expected one release audio phase")
    return result[0]


def verify_spell(skill, before, after):
    old, new = objects(before), objects(after)
    phase, tree = release_phase(old)
    new_phase, new_tree = release_phase(new)
    expect(phase == new_phase and old.keys() == new.keys(), f"{skill}: changed prefab object identities")
    changes = {key for key in old if old[key].get_raw_data() != new[key].get_raw_data()}
    expect(changes == {phase}, f"{skill}: changed objects beyond the release phase")
    expected = 0
    if skill in ORDINARY or skill == 2020300:
        expect(tree["使用音效"] == 0, f"{skill}: expected disabled release")
        tree["使用音效"] = 1
        expected += 1
    expect(tree["使用音效"] == 1 and bool(tree["音效"]), f"{skill}: release is silent")
    clips = [clip for clip in tree["音效"] if clip["声音资源"]["m_PathID"] == SWING_CLIP]
    expect(len(clips) == 1 and clips[0]["声音资源"]["m_FileID"] > 0,
           f"{skill}: original swing clip reference missing")
    if skill in CURVED:
        expect(abs(clips[0]["声音音量"] - 0.30) < 1e-6, f"{skill}: unexpected stock gain")
        old_value, new_value = struct.pack("<f", 0.30), struct.pack("<f", GAIN)
        clips[0]["声音音量"] = struct.unpack("<f", new_value)[0]
        expected += sum(a != b for a, b in zip(old_value, new_value, strict=True))
    expect(tree == new_tree, f"{skill}: release fields differ from the expected audio-only repair")
    return expected


def manifest_bundles(manifest):
    return {row.name: row for row in bundle_table(manifest, len(list(HASH.finditer(manifest))))}


def verify_overlay(stock_manifest, overlay, open_stock, open_overlay):
    old, new = manifest_bundles(stock_manifest), manifest_bundles(overlay)
    names = {skill: f"assets_resbundle_spell_active_{skill}.bundle"
             for skill in ORDINARY | CURVED | CONTROLS}
    for skill, name in sorted(names.items()):
        if skill in CONTROLS and name not in old:
            continue
        prior, current = old[name], new[name]
        expect(prior.dependencies == current.dependencies, f"{skill}: spell dependencies changed")
        if skill in CONTROLS:
            expect(prior == current, f"{skill}: unchanged weapon control received a different bundle")
            continue
        expect(prior.digest != current.digest, f"{skill}: unpatched")
        before = read(open_stock, prior.digest + ".bundle")
        after = read(open_overlay, current.digest + ".bundle")
        old_data = verify_record(stock_manifest, prior, before)
        new_data = verify_record(overlay, current, after)
        expected = verify_spell(skill, before, after)
        expect(sum(a != b for a, b in zip(old_data, new_data, strict=True)) == expected,
               f"{skill}: unexpected non-audio UnityFS byte change")


def check_version(version, patch, open_overlay):
    leaf = f"{PREFIX}_{version}"
    manifest = read(open_overlay, leaf + ".bytes")
    expect(version != patch and source_edition(version) == source_edition(patch),
           f"{patch}: overlay version does not identify its source edition")
    expect(read(open_overlay, leaf + ".hash") == hashlib.md5(manifest).hexdigest().encode("ascii"),
           f"{patch}: overlay manifest .hash mismatch")
    return manifest


def sandbox_mount(source, root):
    mount = copy(source)
    mount.root = root
    mount.stock = root / ".of-plaza-stock"
    mount.private_copy = True
    mount.plaza_config = None
    mount.plaza_versions = {}
    mount._meta = source._meta.copy()
    mount._bundles = source._bundles.copy()

    def read_checked(path, digest, algorithm, size):
        reader = mount if path.is_relative_to(root) else source
        return Assets._verified_stream(reader, path, digest, algorithm, size)

    mount._verified_stream = read_checked
    return mount


def verify_dispatch(source, label):
    name = f"{PREFIX}_{source.patch}.bytes"
    original = read(source.open_stock, name)
    from realm_plaza import CN, themes

    now = datetime(2026, 12, 4, 12, tzinfo=CN)
    with TemporaryDirectory(prefix="ofsf-axe-qa-") as folder:
        mount = sandbox_mount(source, Path(folder).resolve())
        version = mount.select_plaza({}, instant=now)
        manifest = check_version(version, source.patch, mount.open)
        verify_overlay(original, manifest, source.open_stock, mount.open)
        expect(read(mount.open, PREFIX + ".version") == version.encode("ascii"),
               f"{label}: wrong served version pointer")
        manifest_cache = mount.root / "ManifestFiles"
        manifest_cache.mkdir()
        for extension in (".bytes", ".hash"):
            leaf = f"{PREFIX}_{version}{extension}"
            (manifest_cache / leaf).write_bytes(read(mount.open, leaf))
        restored = _stock_patch(version.encode("ascii"), manifest_cache, mount.stock, True,
                                series=RESOURCE_SERIES[mount.build])
        expect(restored == mount.baseline_patch, f"{label}: overlay cannot recover source version")
        bundles = manifest_bundles(original)
        for skill in ORDINARY | CURVED:
            name = f"assets_resbundle_spell_active_{skill}.bundle"
            row = bundles[name]
            expect((mount.stock / (row.digest + ".bundle")).is_file(),
                   f"{skill}: original bundle is unavailable after an overlay")
        stage = {
            "theme": next(iter(themes())), "activities": [], "arcade": 0,
            "opens_at": "2026-12-01 00:00:00", "closes_at": "2026-12-07 00:00:00",
        }
        scheduled = mount.select_plaza(stage, instant=now)
        expect(scheduled != version, f"{label}: calendar did not switch to a separate overlay")
        scheduled_manifest = check_version(scheduled, source.patch, mount.open)
        verify_overlay(original, scheduled_manifest, source.open_stock, mount.open)
        expect(mount.select_plaza({}, instant=now) == version, f"{label}: nondeterministic overlay version")
    print(f"PASS {label}: {source.patch} -> {version}, seven targeted swings, scheduled plaza and stock rollback")


def verify_extra_manifest(path, installed):
    original = path.read_bytes()
    patch = path.stem.removeprefix(PREFIX + "_")
    version, files, _ = apply(original, patch, patch, {}, installed.open_stock, PREFIX)
    expect(bool(files), f"{patch}: resource overlay was not generated")

    def open_overlay(leaf):
        return io.BytesIO(files[leaf])

    manifest = check_version(version, patch, open_overlay)
    verify_overlay(original, manifest, installed.open_stock, open_overlay)
    print(f"PASS stand-alone stock manifest {patch}: {version}, all seven targeted swings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", nargs="+", type=Path, help="Verified installed stock PC client root")
    parser.add_argument("--manifest", action="append", default=[], type=Path,
                        help="Additional official stock manifest using bundles shared with the first client")
    parser.add_argument("--resource-deltas", type=Path,
                        help="Also verify TapTap ReleaseView using a directory of publisher-pinned release ZIPs")
    args = parser.parse_args()
    try:
        import UnityPy
        expect(callable(getattr(UnityPy, "load", None)), "Install UnityPy for real asset verification")
        mounts = [Assets(root) for root in args.client]
        for source in mounts:
            verify_dispatch(source, source.build)
        for manifest in args.manifest:
            verify_extra_manifest(manifest, mounts[0])
        if args.resource_deltas:
            from realm_resource_versions import ReleaseView

            source = next((mount for mount in mounts if mount.build == BUILD), None)
            expect(source is not None, "ReleaseView verification needs a TapTap client")
            opened = copy(source)
            opened.private_copy = False  # Keep the input installation read-only.
            original = (args.resource_deltas / f"{PATCH}.zip").read_bytes()
            for patch in TAPTAP_RESOURCES.patches:
                delta = (args.resource_deltas / f"{patch}.zip").read_bytes()
                release = ReleaseView(opened, patch, delta, original)
                verify_dispatch(release, "TapTap server-pinned ReleaseView")
    except (ImportError, OSError, KeyError, ValueError, struct.error) as error:
        parser.exit(1, f"FAIL: {error}\n")


if __name__ == "__main__":
    main()
