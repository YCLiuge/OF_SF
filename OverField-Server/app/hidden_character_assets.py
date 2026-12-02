"""Edit two native protobuf TextAssets in the digest-pinned PC configuration packages."""
import struct
from functools import lru_cache
import hashlib
from pathlib import Path

from hidden_characters import CONFIG_FIELDS, PORTRAITS, PORTRAIT_SLOTS, ROLES, artwork, overrides

PORTRAIT_BUNDLE = b"of_role_portraits.bundle"
PORTRAIT_SHA = "3da81284786d11f4fdef6cf55b215bafa8dd11f1b7de32b6af73ead1282b422c"
PORTRAIT_CRC = 0xb0a7f3a1


@lru_cache(maxsize=1)
def portrait_bundle():
    data = (Path(__file__).resolve().parents[1] / "resources/operator/role-portraits.bundle").read_bytes()
    if hashlib.sha256(data).hexdigest() != PORTRAIT_SHA:
        raise ValueError("Unexpected role portraits")
    paths = tuple(f"Texture/Role/{key}/{kind}".encode() for key in PORTRAITS for kind in PORTRAIT_SLOTS)
    return PORTRAIT_BUNDLE, PORTRAIT_CRC, data, paths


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
