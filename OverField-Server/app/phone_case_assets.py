"""Add rendered phone-case sprites to the selected, verified YooAsset manifest."""
from functools import lru_cache
import hashlib
from pathlib import Path
import struct
import zlib

from client_build_catalog import EVENING_PATCH, NOVEMBER_PATCH, RESOURCE_SERIES, TAPTAP_RESOURCES

CASE_IDS = tuple(key for key in range(7000, 7020) if key not in (7006, 7012))
BUNDLE_NAME = b"of_phone_case_previews.bundle"
BUNDLE_SHA = "9508ac9fbe1ff05185bc44112b7da48a2ef537a911033e6f62d6913e039bbe88"
UNITY_CRC = 0x11b827b3
ART_ROOT = b"Assets/Development/Arts/UI/Atlas/CN/ResBundle/"
# ReleaseView keeps the November 7 InjectFix record when switching either
# November 25 resource release. Both inputs came from the verified original files.
PINNED_MANIFESTS = {
    NOVEMBER_PATCH: "deb02d6966fc28abd86467613fd44f19749264329f07a2ceff6c3cd5c7f5565c",
    EVENING_PATCH: "ecdcf110c1ca9ea0e93b9ce3157e4dbe7b4bdd14fa9dc2d24ff9497dcef74d7d",
}


def icon_path(key):
    return f"Texture/Case/{key}".encode("ascii")


def _string(data):
    return struct.pack("<H", len(data)) + data


@lru_cache(maxsize=1)
def preview_bundle():
    data = (Path(__file__).resolve().parents[1] / "resources/operator/phone-case-previews.bundle").read_bytes()
    if hashlib.sha256(data).hexdigest() != BUNDLE_SHA:
        raise ValueError("Unexpected phone case preview resource")
    return data


def add_to_manifest(manifest, patch):
    from game_dispatch import HASH
    digest = hashlib.sha256(manifest).hexdigest()
    count = next((v.bundle_count for series in RESOURCE_SERIES.values()
                  for version, v in series.patches.items() if version == patch and v.digest == digest), None)
    if PINNED_MANIFESTS.get(patch) == digest:
        count = TAPTAP_RESOURCES.patches[patch].bundle_count
    if count is None:
        raise ValueError("Unsupported phone case preview manifest")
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
    new_entries = b"".join(bytes(2) + _string(ART_ROOT + icon_path(key) + b".png") + bytes(4) + struct.pack("<I", count)
                           for key in CASE_IDS)
    bundle = preview_bundle()
    file_hash = hashlib.md5(bundle).hexdigest()
    file_crc = struct.pack("<I", zlib.crc32(bundle)).hex().encode("ascii")
    new_record = (_string(BUNDLE_NAME) + struct.pack("<I", UNITY_CRC) + _string(file_hash.encode("ascii"))
                  + _string(file_crc) + struct.pack("<QBHH", len(bundle), 0, 0, 0))
    updated = (manifest[:assets_at] + struct.pack("<I", assets_count + len(CASE_IDS))
               + manifest[assets_at+4:bundles_at] + new_entries + struct.pack("<I", count+1)
               + manifest[bundles_at+4:] + new_record)
    return updated, file_hash + ".bundle", bundle
