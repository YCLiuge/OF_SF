"""Append independently addressed sprite bundles to a verified retail PC manifest."""
from functools import lru_cache
import hashlib
from pathlib import Path
import struct
import zlib

from client_build_catalog import EVENING_PATCH, NOVEMBER_PATCH, RESOURCE_SERIES, TAPTAP_RESOURCES

ART_ROOT = b"Assets/Development/Arts/UI/Atlas/CN/ResBundle/"
# ReleaseView keeps the November 7 InjectFix record when switching either
# November 25 resource release. Both inputs came from the verified original files.
PINNED_MANIFESTS = {
    NOVEMBER_PATCH: "deb02d6966fc28abd86467613fd44f19749264329f07a2ceff6c3cd5c7f5565c",
    EVENING_PATCH: "ecdcf110c1ca9ea0e93b9ce3157e4dbe7b4bdd14fa9dc2d24ff9497dcef74d7d",
}


# Activity 260514013 (wheel 7024) references these four CN sprites in both PC
# clients. The national manifests omit the bundle; both Steam manifests ship it.
ZONGZI_WHEEL_PATH = "Texture/Background/activity/扭蛋机21-浓浓粽意/"
ZONGZI_WHEEL_ICONS = ("btn_activity_cebianlan", "bg_activity_beijing_2", "img_phone_banner", "bg_activity_logo")


@lru_cache(maxsize=1)
def zongzi_wheel_bundle():
    source = Path(__file__).resolve().parents[1] / "resources/operator/zongzi-wheel.bundle"
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != "d5be95fee55b6064c60d5205cd0fa3f5151ab2cda496c7d6ebec13b122b2811f":
        raise ValueError("Unexpected retail Dragon Boat Festival capsule artwork")
    name = "assets_development_arts_ui_atlas_cn_resbundle_texture_background_activity_扭蛋机21-浓浓粽意.bundle"
    paths = tuple((ZONGZI_WHEEL_PATH + icon).encode("utf-8") for icon in ZONGZI_WHEEL_ICONS)
    return name.encode("utf-8"), 0xcd9c8adc, data, paths


def _string(data):
    return struct.pack("<H", len(data)) + data


def add_bundles(manifest, patch, bundles):
    from game_dispatch import HASH
    digest = hashlib.sha256(manifest).hexdigest()
    count = next((v.bundle_count for series in RESOURCE_SERIES.values()
                  for version, v in series.patches.items() if version == patch and v.digest == digest), None)
    if PINNED_MANIFESTS.get(patch) == digest:
        count = TAPTAP_RESOURCES.patches[patch].bundle_count
    if count is None:
        raise ValueError("Unsupported PC sprite manifest")
    marker = _string(b"DefaultPackage") + _string(patch.encode("ascii"))
    assets_at = manifest.index(marker) + len(marker)
    assets_count, = struct.unpack_from("<I", manifest, assets_at)
    first = HASH.search(manifest)
    name_end = first.start() + len(b".bundle")
    bundles_at = manifest.rfind(struct.pack("<I", count), max(assets_at, name_end-65541), first.start())
    if bundles_at < 0 or bundles_at + 6 + struct.unpack_from("<H", manifest, bundles_at + 4)[0] != name_end:
        raise ValueError("Unexpected YooAsset bundle table")
    # A source entry checks the address, GUID, tag and bundle-index layout.
    example = ART_ROOT + b"Texture/Item/shoujike/shoujike_6.png"
    start = manifest.index(_string(example)) - 2
    if manifest[start:start+4+len(example)+4] != bytes(2) + _string(example) + bytes(4):
        raise ValueError("Unexpected YooAsset asset record")
    entries, records, files = bytearray(), bytearray(), {}
    added = 0
    for index, (name, unity_crc, bundle, paths) in enumerate(bundles, start=count):
        for path in paths:
            entries.extend(bytes(2) + _string(ART_ROOT + path + b".png") + bytes(4) + struct.pack("<I", index))
            added += 1
        digest = hashlib.md5(bundle).hexdigest()
        crc = struct.pack("<I", zlib.crc32(bundle)).hex().encode("ascii")
        records.extend(_string(name) + struct.pack("<I", unity_crc) + _string(digest.encode("ascii"))
                       + _string(crc) + struct.pack("<QBHH", len(bundle), 0, 0, 0))
        files[digest + ".bundle"] = bundle
    updated = (manifest[:assets_at] + struct.pack("<I", assets_count + added)
               + manifest[assets_at+4:bundles_at] + entries + struct.pack("<I", count+len(bundles))
               + manifest[bundles_at+4:] + records)
    return updated, files
