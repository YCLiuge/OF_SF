"""Derive two TapTap combat sound flags from the player's installed, verified resources."""
from datetime import datetime, timedelta
import hashlib
import struct
import zlib

from plaza_assets import _lz4

BUILD = "2026-10-21-14-05-50"
PATCH = "2026-11-25-19-54-41"
MANIFEST_SHA256 = "c5c6219f13c7cbac864e4cb04929979997fbe22e0d137ce5023edc89f52668c5"
# Offsets in the uncompressed UnityFS data. In each pinned file exactly one byte
# changes when the release phase's 使用音效 field is serialized as true.
SKILLS = (
    ("8e19ec0b83473bb7b96c19e507840b7f",
     "dc46c00547acb81077b2b04c59e94c8719248ffb9466ff495da1d84e1222b2a2", 123424),
    ("88e07470f9ced95ac67bfa9449d5a20c",
     "8af7159f8f10960699340f3cf2865733fda239da3c9b6af159e4cd864cff07fa", 135356),
)


def _enable(blob, sha256, flag_position):
    if hashlib.sha256(blob).hexdigest() != sha256:
        raise ValueError("Unknown battle-axe prefab")
    header = blob.index(b"\0", blob.index(b"\0", 12) + 1) + 1
    length, packed_size, info_size, flags = struct.unpack_from(">QIII", blob, header)
    if length != len(blob) or flags != 0x243:
        raise ValueError("Unexpected UnityFS header")
    start = (header + 20 + 15) & ~15
    info = _lz4(blob[start:start + packed_size], info_size)
    count, = struct.unpack_from(">I", info, 16)
    cursor = (start + packed_size + 15) & ~15
    blocks = []
    position = old_crc = new_crc = 0
    for index in range(count):
        entry = 20 + 10 * index
        size, compressed, mode = struct.unpack_from(">IIH", info, entry)
        raw = blob[cursor:cursor + compressed]
        cursor += compressed
        node = _lz4(raw, size) if mode else bytearray(raw)
        old_crc = zlib.crc32(node, old_crc)
        if position <= flag_position < position + size:
            at = flag_position - position
            if node[at] != 0:
                raise ValueError("Unexpected existing battle-axe sound flag")
            node[at] = 1
            raw = node
            struct.pack_into(">IIH", info, entry, size, size, 0)
        new_crc = zlib.crc32(node, new_crc)
        blocks.append(raw)
        position += size
    if cursor != len(blob) or flag_position >= position:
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


def apply(stock_manifest, version, files, open_stock, prefix):
    """Compose with the selected calendar, or retain it if either input is unavailable."""
    if hashlib.sha256(stock_manifest).hexdigest() != MANIFEST_SHA256:
        return version, files
    previous = prefix + "_" + version
    manifest = files.get(previous + ".bytes", stock_manifest)
    if manifest.count(version.encode("ascii")) != 1:
        return version, files
    added = {}
    try:
        for digest, sha256, offset in SKILLS:
            with open_stock(digest + ".bundle") as stream:
                original = stream.read()
            changed, old_crc, new_crc = _enable(original, sha256, offset)
            old = _record(original, old_crc)
            if manifest.count(old) != 1:
                return version, files
            manifest = manifest.replace(old, _record(changed, new_crc))
            added[hashlib.md5(changed).hexdigest() + ".bundle"] = changed
    except (OSError, ValueError):
        return version, files
    from hidden_characters import package_version, supports_roster
    digest = hashlib.sha256(manifest).hexdigest()
    if supports_roster(version):
        from client_build_catalog import source_edition
        stamp = package_version(digest, source_edition(version))
    else:
        stamp = (datetime(2100, 1, 1) + timedelta(seconds=int(digest[:9], 16))).strftime("%Y-%m-%d-%H-%M-%S")
    manifest = manifest.replace(version.encode("ascii"), stamp.encode("ascii"))
    name = prefix + "_" + stamp
    served = {k: v for k, v in files.items() if k not in (previous + ".bytes", previous + ".hash")}
    served.update(added)
    served[name + ".bytes"] = manifest
    served[name + ".hash"] = hashlib.md5(manifest).hexdigest().encode("ascii")
    return stamp, served

