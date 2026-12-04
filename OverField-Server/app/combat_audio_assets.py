"""Restore authored PC axe swing sounds in the local YooAsset resource mirror."""
import hashlib
import struct
import zlib

from client_build_catalog import BILIBILI_EVENING, EVENING_PATCH, NOVEMBER_PATCH, PATCH, RESOURCE_SERIES
from plaza_assets import _lz4
from sprite_manifest import PINNED_MANIFESTS

AUDIO_PATCHES = {PATCH, NOVEMBER_PATCH, EVENING_PATCH, BILIBILI_EVENING}

_ENABLE = (b"\x00", b"\x01")
_LOUDER = (struct.pack("<f", 0.30), struct.pack("<f", 0.45))
# The offsets refer to decoded UnityFS data, pinned to the exact retail bytes.
# 2020100–2: retain the stock clips and enable the three ground releases.
# 2020300–3: enable the first release and raise only the swing clip gain.
SKILLS = {
    "8e19ec0b83473bb7b96c19e507840b7f": (
        "dc46c00547acb81077b2b04c59e94c8719248ffb9466ff495da1d84e1222b2a2",
        ((123424, *_ENABLE),),
    ),
    "88e07470f9ced95ac67bfa9449d5a20c": (
        "8af7159f8f10960699340f3cf2865733fda239da3c9b6af159e4cd864cff07fa",
        ((135356, *_ENABLE),),
    ),
    "9821ea4f9f8e614ce5ad67653e74781c": (
        "00585d013d6d41f3268d43445ee7f915aa1ce139ee8656a620e3b5a3a51f5a6f",
        ((131668, *_ENABLE),),
    ),
    "7b01fa32deb5b8dc8c638e389f75b9e7": (
        "5fa1acf50e463bb251166b71cdcc96df19f784b07a28b4cc5586c4f1ce438fde",
        ((273156, *_ENABLE), (273180, *_LOUDER)),
    ),
    "079b47c7999544ac0b0a96808e2c7406": (
        "d14be71e1f306684f7ec2d95a1485e4759eafc72cb8dcbe9f7d1d7d3f2d8b428",
        ((118716, *_LOUDER),),
    ),
    "ad92f19ad4e1e2571123ca94f6d601ea": (
        "d5c67cab5dd50d2a4e685680362ea6fa93cc96f6cf873ca94a00f9602af5c391",
        ((131004, *_LOUDER),),
    ),
    "b225c10ee93ff9e659a17812c7798262": (
        "62c9c41ed12b21e914c7c43822738addb4b16b4758287b1dbdfdb7cd9cfa7fc9",
        ((122212, *_LOUDER),),
    ),
}


def _edit_bundle(blob, sha256, edits):
    if hashlib.sha256(blob).hexdigest() != sha256:
        raise ValueError("Unknown battle-axe prefab")
    header = blob.index(b"\x00", blob.index(b"\x00", 12) + 1) + 1
    length, packed_size, info_size, flags = struct.unpack_from(">QIII", blob, header)
    if length != len(blob) or flags != 0x243:
        raise ValueError("Unexpected UnityFS header")
    start = (header + 20 + 15) & ~15
    info = _lz4(blob[start:start + packed_size], info_size)
    count, = struct.unpack_from(">I", info, 16)
    cursor = (start + packed_size + 15) & ~15
    blocks = []
    position = old_crc = new_crc = applied = 0
    for index in range(count):
        entry = 20 + 10 * index
        size, compressed, mode = struct.unpack_from(">IIH", info, entry)
        raw = blob[cursor:cursor + compressed]
        cursor += compressed
        node = _lz4(raw, size) if mode else bytearray(raw)
        old_crc = zlib.crc32(node, old_crc)
        changed = False
        for offset, before, after in edits:
            at = offset - position
            if not 0 <= at < size:
                continue
            end = at + len(before)
            if end > size or len(before) != len(after) or node[at:end] != before:
                raise ValueError("Unexpected stock axe audio setting")
            node[at:end] = after
            applied += 1
            changed = True
        if changed:
            raw = node
            struct.pack_into(">IIH", info, entry, size, size, 0)
        new_crc = zlib.crc32(node, new_crc)
        blocks.append(raw)
        position += size
    if cursor != len(blob) or applied != len(edits):
        raise ValueError("Unexpected battle-axe block layout")
    data_start = (start + len(info) + 15) & ~15
    out = bytearray(blob[:start])
    struct.pack_into(">QIII", out, header, data_start + sum(map(len, blocks)), len(info), len(info), flags & ~63)
    out.extend(info)
    out.extend(bytes(data_start - len(out)))
    out.extend(b"".join(blocks))
    return bytes(out), old_crc, new_crc


def _record(raw, crc):
    return (struct.pack("<IH", crc, 32) + hashlib.md5(raw).hexdigest().encode("ascii")
            + b"\x08\x00" + struct.pack("<I", zlib.crc32(raw)).hex().encode("ascii")
            + struct.pack("<Q", len(raw)))


def _verified_manifest(manifest, patch):
    if patch not in AUDIO_PATCHES:
        return False
    digest = hashlib.sha256(manifest).hexdigest()
    return PINNED_MANIFESTS.get(patch) == digest or any(
        (entry := series.patches.get(patch)) is not None and entry.digest == digest
        for series in RESOURCE_SERIES.values()
    )


def apply(stock_manifest, patch, version, files, open_stock, prefix):
    """Compose the corrected skills with the selected calendar."""
    fallback = version, files, ()
    if not _verified_manifest(stock_manifest, patch):
        return fallback
    previous = f"{prefix}_{version}"
    manifest = files.get(previous + ".bytes", stock_manifest)
    marker = version.encode("ascii")
    if manifest.count(marker) != 1:
        return fallback
    added, originals = {}, []
    try:
        for digest, (sha256, edits) in SKILLS.items():
            stock_name = digest + ".bundle"
            with open_stock(stock_name) as stream:
                original = stream.read()
            changed, old_crc, new_crc = _edit_bundle(original, sha256, edits)
            old = _record(original, old_crc)
            if manifest.count(old) != 1:
                return fallback
            manifest = manifest.replace(old, _record(changed, new_crc))
            added[hashlib.md5(changed).hexdigest() + ".bundle"] = changed
            originals.append((stock_name, original))
    except (OSError, ValueError):
        return fallback

    from client_build_catalog import private_package_version
    stamp = private_package_version(hashlib.sha256(manifest).hexdigest(), patch)
    manifest = manifest.replace(marker, stamp.encode("ascii"))
    name = f"{prefix}_{stamp}"
    served = {k: v for k, v in files.items() if k not in (previous + ".bytes", previous + ".hash")}
    served.update(added)
    served[name + ".bytes"] = manifest
    served[name + ".hash"] = hashlib.md5(manifest).hexdigest().encode("ascii")
    return stamp, served, tuple(originals)
