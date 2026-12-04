"""Edit two native protobuf TextAssets in the digest-pinned PC configuration packages."""
import struct
from functools import lru_cache
import hashlib
from pathlib import Path

from hidden_characters import CONFIG_FIELDS, PORTRAITS, PORTRAIT_SLOTS, ROLES, artwork, overrides

PORTRAIT_BUNDLE = b"of_role_portraits.bundle"
PORTRAIT_SHA = "1c7e1bcbee23c8ccaa5d692f105a396919ebbbbdc1d5ad2510e466259d862670"
_CARD_SLOTS = ("bar", "face")
_DETAIL_SLOTS = tuple(slot for slot in PORTRAIT_SLOTS if slot not in _CARD_SLOTS)


_PORTRAIT_FILES = {
    "role-portrait-cards.bundle": (0x59358633,
        "7092b4525c62cbc36878d7643cefef2d4a6f23fa56e6f65d7a7d1669484ac58f"),
    "role-portrait-102003.bundle": (0x8ce6b241,
        "90c2ec50123e27066ed4cffa76a88ad1cc4e888344161d84ed7ac0a0404b7a27"),
    "role-portrait-102004.bundle": (0xcc712c10,
        "20f910e113b74ca467c63336b6f5d201ac0f52a0b5b866005da69749544df6e5"),
    "role-portrait-103001.bundle": (0xe98a6985,
        "f59473f6bf5d2b4b739d271a62b3b301f502bf0935c9da7982ac35307e0d6c5a"),
    "role-portrait-202003.bundle": (0x9833ef8c,
        "e0a02165277c0a9251a83fa5d28ed906bf57e18d1a0e9de83c5e5cffc6cb9936"),
    "role-portrait-302001.bundle": (0x86b8860a,
        "4900dbd99f9f9d94a5b608678e25dca500b32c6939b5026650c282c6df34b923"),
    "role-portrait-402001.bundle": (0x80b4a74b,
        "48503368a3ec3cf71705a95784d56db97a9c2b3bbe0156568677b5718e15b06b"),
    "role-portrait-403003.bundle": (0x2419f9ea,
        "c22b1794569a29cb75b72872423b630b08d663e553b3e9fc2f1533ae05020c85"),
}


def portrait_groups():
    # List cards and avatar grids can use the same lightweight bundle.
    groups = [("role-portrait-cards.bundle", PORTRAITS, _CARD_SLOTS)]
    groups.extend((f"role-portrait-{actor}.bundle", (actor,), _DETAIL_SLOTS) for actor in PORTRAITS)
    for filename, actors, slots in groups:
        logical_name = ("of_" + filename.replace("-", "_")).encode("ascii")
        paths = tuple(f"Texture/Role/{actor}/{slot}".encode("ascii") for actor in actors for slot in slots)
        yield filename, logical_name, paths


@lru_cache(maxsize=1)
def portrait_bundles():
    folder = Path(__file__).resolve().parents[1] / "resources/operator"
    bundles = []
    for filename, logical_name, paths in portrait_groups():
        crc, digest = _PORTRAIT_FILES[filename]
        data = (folder / filename).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected role portraits: {filename}")
        bundles.append((logical_name, crc, data, paths))
    return tuple(bundles)


def _encode(value):
    out = bytearray()
    while value >= 128:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _field(key, value):
    if isinstance(value, bytes):
        return _encode(key << 3 | 2) + _encode(len(value)) + value
    return _encode(key << 3) + _encode(value)


def _parts(data):
    # The native Character and UI containers only use integers and byte strings.
    from plaza_assets import _varint
    pos = 0
    while pos < len(data):
        start = pos
        tag, pos = _varint(data, pos)
        value, pos = _varint(data, pos)
        if tag & 7 == 2:
            end = pos + value
            if end > len(data):
                raise ValueError("Invalid native character configuration length")
            value, pos = data[pos:end], end
        elif tag & 7:
            raise ValueError("Unexpected native character configuration field")
        yield tag >> 3, value, data[start:pos]


def _role_values(row):
    from plaza_assets import _varint
    by_number = {v: k for k, v in CONFIG_FIELDS.items()}
    result = {}
    for number, value, _ in _parts(row):
        name = by_number.get(number)
        if not name:
            continue
        if number in (13, 14, 15, 16, 24):
            values = result.setdefault(name, [])
            if isinstance(value, bytes):
                pos = 0
                while pos < len(value):
                    item, pos = _varint(value, pos)
                    values.append(item)
            else:
                values.append(value)
        else:
            result[name] = value.decode() if isinstance(value, bytes) else value
    return result


def _update_groups(data, sheet):
    groups = []
    for group_id, group, raw in _parts(data):
        if group_id != 1 and (sheet != "UI" or group_id != 2):
            groups.append(raw)
            continue
        changes = {}
        if sheet == "Character":
            rows = {next(_parts(row))[1]: _role_values(row) for key, row, _ in _parts(group) if key == 1}
            for role_id, fields in overrides(rows).items():
                change = {}
                for key, value in fields.items():
                    if isinstance(value, list):
                        value = b"".join(_encode(v) for v in value)
                    elif isinstance(value, str):
                        value = value.encode()
                    number = CONFIG_FIELDS[key]
                    change[number] = _field(number, value)
                changes[role_id] = change
        else:
            for key in ROLES:
                changes[key] = {2: b"".join(_field(2, s.encode()) for s in artwork(key, group_id))}
        output = bytearray()
        for key, row, original in _parts(group):
            role_id = next(_parts(row))[1] if key == 1 else None
            change = changes.pop(role_id, None)
            if change is None:
                output.extend(original)
                continue
            retained = b"".join(v for field, _, v in _parts(row) if field not in change)
            output.extend(_field(1, retained + b"".join(change.values())))
        if changes:
            raise ValueError(f"Missing {sheet} character rows in group {group_id}: {sorted(changes)}")
        groups.append(_field(group_id, bytes(output)))
    return b"".join(groups)


_PATH_IDS = {"Character": -977349258587244111, "UI": -1346192939294460554}


def text_asset(node, sheet):
    """Locate object metadata, object start/size and its protobuf body in the serialized file."""
    data_start, = struct.unpack_from(">Q", node, 32)
    marker = struct.pack("<q", _PATH_IDS[sheet])
    meta = node.find(marker, 0, data_start)
    if meta < 0 or node.find(marker, meta+8, data_start) >= 0:
        raise ValueError(f"Missing or ambiguous {sheet} object")
    relative, size = struct.unpack_from("<QI", node, meta+8)
    start = data_start + relative
    length, = struct.unpack_from("<I", node, start)
    if node[start+4:start+4+length] != sheet.encode():
        raise ValueError(f"Unexpected {sheet} TextAsset name")
    prefix_size = (4+length+3) & ~3
    script_size, = struct.unpack_from("<I", node, start+prefix_size)
    begin = start+prefix_size+4
    if ((prefix_size+4+script_size+3) & ~3) != size:
        raise ValueError(f"Unexpected {sheet} TextAsset bounds")
    return meta, start, size, begin, script_size


def apply(node):
    # SerializedFile v22 object offsets are relative to its data section. Small
    # replacements stay in their original allocation. Growing objects are moved
    # to the aligned end, without shifting unchanged objects or bundle blocks.
    if struct.unpack_from(">I", node, 8)[0] != 22 or struct.unpack_from(">Q", node, 24)[0] != len(node):
        raise ValueError("Unexpected character asset file header")
    data_start, = struct.unpack_from(">Q", node, 32)
    for sheet in _PATH_IDS:
        meta, start, size, begin, script_size = text_asset(node, sheet)
        prefix_size = begin - start - 4
        result = _update_groups(bytes(node[begin:begin+script_size]), sheet)
        payload = node[start:start+prefix_size] + struct.pack("<I", len(result)) + result
        payload.extend(bytes(-len(payload) % 4))
        if len(payload) > size:
            node.extend(bytes(-len(node) % 8))
            start = len(node)
        node[start:start+len(payload)] = payload
        struct.pack_into("<QI", node, meta+8, start-data_start, len(payload))
    struct.pack_into(">Q", node, 24, len(node))
