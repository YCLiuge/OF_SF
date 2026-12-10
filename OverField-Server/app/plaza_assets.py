"""Build a private, content-addressed YooAsset data package for the PC 1.1.12 plaza."""
import hashlib
import struct
import zlib

from realm_plaza import KOI, koi_deadline, controlled_activities, photo_deadline, photo_editions
import phone_case_assets
from social_query import FRIEND_LIMIT

STOCK_BUNDLE = "e49d461782ed9bf3309d2c35662e132a"
NOVEMBER_BUNDLE = "4479579c8fb33fb720ec2dadebe34778"
EVENING_BUNDLE = "63fd83b3b51cecbc1d604f40f76db609"
STEAM_BUNDLE = "8e5209607608c9f21858e9ab8cc1901c"
STEAM_NOVEMBER_BUNDLE = "67119e90eb02d8f49e242dbf13ac9bf4"
# TextAsset payload bounds verified against each digest-pinned serialized file.
SHEETS = {"BlessingTree":(11185388,19948), "Scene": (10000616, 21774), "Activity": (8130600, 19041), "SeasonalMiniGames": (7522068, 191),
          "ActivityJinli": (11632344,39), "NPC": (11760004,14188), "ActivityFashionShow": (719004,186)}
SHEETS_NOVEMBER = {"BlessingTree":(11186676,19948), "Scene":(10002432,21245), "Activity":(8132416,19041),
                   "SeasonalMiniGames":(7523836,191),"ActivityJinli":(11633632,39),"NPC":(11761292,14188),
                   "ActivityFashionShow":(719004,186)}
SHEETS_EVENING = {"BlessingTree":(11267716,19948), "Scene":(10083472,21245), "Activity":(8213456,19041),
                  "SeasonalMiniGames":(7604876,191),"ActivityJinli":(11714672,39),"NPC":(11842332,14188),
                  "ActivityFashionShow":(719004,186)}
KNOWN_BUNDLES = {STOCK_BUNDLE:(SHEETS,b"39ae3d4a",0xb04965e4), NOVEMBER_BUNDLE:(SHEETS_NOVEMBER,b"af6e22c5",0xbad7850d),
                 EVENING_BUNDLE:(SHEETS_EVENING,b"cd728b48",0x41ded439),
                 STEAM_BUNDLE:(None,b"7bcd2294",0xdf52437c), STEAM_NOVEMBER_BUNDLE:(None,b"1b2d0a89",0x387472f9)}
# Each TextAsset offset is bound to the original bundle digest.
ITEM_ICON_SHEETS = {STOCK_BUNDLE: (5437228, 1140537), NOVEMBER_BUNDLE: (5437484, 1140537),
                    EVENING_BUNDLE: (5511884, 1144065),
                    STEAM_BUNDLE: (12229092, 1103433), STEAM_NOVEMBER_BUNDLE: (12362988, 1105738)}
# Original Dungeon and Abyss TextAssets for the supported resource editions.
ABYSS_SHEETS = {
    STOCK_BUNDLE: ((7668024, 50396), (8056280, 18080)),
    NOVEMBER_BUNDLE: ((7669792, 50396), (8058096, 18080)),
    EVENING_BUNDLE: ((7750832, 50396), (8139136, 18080)),
    STEAM_BUNDLE: ((14373304, 49079), (18955096, 18245)),
    STEAM_NOVEMBER_BUNDLE: ((14512176, 49079), (19118560, 18245)),
}
_GIFT = b"Texture/Item/Item/Libao/"
_CHEST = b"Texture/Item/Item/item_baoxiang_03"
_NOSE = b"Texture/Item/Facejewelry/Fashion_31"
_PET = b"Texture/Item/Pet/Item/"
_ITEM = b"Texture/Item/Item/"
ITEM_ICONS = {
    key: ((_GIFT + f"{'item' if key == 6023110 else 'Item'}_libao_{key}".encode(), _GIFT, _GIFT),
          (_CHEST, _CHEST, _GIFT))
    for key in (6021000, 6021010, 6021020, 6021030, 6023110)
}
ITEM_ICONS.update({
    4200314: ((b"Texture/Item/Jewelry/Fashion_31", b"Texture/Item/Jewelry/",
               b"Texture/Item/Jewelry/xiangqing_Fashion_31"),
              (_NOSE, b"Texture/Item/Jewelry/", _NOSE)),
    200100000: ((_PET + b"Icon_BackpackExpansion", _PET, _PET),
                (b"Texture/Icon/icon_beibaorongliang_01", _PET, _PET)),
})


def _card_icons(missing, available):
    return ((_ITEM + missing, _ITEM + missing + b"_128", _ITEM),
            (_ITEM + available, _ITEM + available + b"_128", _ITEM))


# Use the installed activation-card art for the respective gift cards. The third
# intimacy gift uses the first intimacy gift's art and clears its unused detail path.
# These three rows together preserve the serialized TextAsset width.
GIFT_ICON_FIXES = {
    129: _card_icons(b"icon_yuekazengsong", b"icon_yuekajihuo"),
    130: _card_icons(b"icon_BPkazengsong", b"icon_BPkajihuo"),
    1503: ((_ITEM, _ITEM, _ITEM), (_ITEM + b"item_tangguo_01", _ITEM + b"item_tangguo_01", b"")),
}

# The two published sprites retain their original paths. The remaining cases
# have previews rendered from the corresponding native mesh and base material.
_CASES = b"Texture/Item/shoujike/"
PHONE_ICON_FIXES = {
    key: ((_CASES + f"shoujike_{key-7000}".encode(), _CASES + f"shoujike_{key-7000}_128".encode(), _CASES),
          (phone_case_assets.icon_path(key), phone_case_assets.icon_path(key), _CASES))
    for key in phone_case_assets.CASE_IDS
}
_WALL = b"Texture/MobileWallpaper/"
PHONE_ICON_FIXES[8203] = ((_WALL + b"icon_wallpaper_203", _WALL + b"wallpaper_poster_203", _WALL),
                          (_WALL + b"wallpaper_poster_203", _WALL + b"wallpaper_poster_203", _WALL))


def item_icon_replacements(digest):
    if digest in (STEAM_BUNDLE, STEAM_NOVEMBER_BUNDLE):
        return GIFT_ICON_FIXES | PHONE_ICON_FIXES
    return ITEM_ICONS | PHONE_ICON_FIXES | (GIFT_ICON_FIXES if digest == EVENING_BUNDLE else {})

# The 11/25 table rescheduled rows 45–58. Each replacement refers to the identical prefab path.
NOVEMBER_THEME_ROWS={45:22,46:23,47:20,49:21,50:4,51:5,52:6,53:7,54:8,55:9,56:10,57:11,58:23}
OFF_START, OFF_END = "2000-01-01 00:00:00", "2000-01-01 00:00:01"


def _lz4(src, expected):
    data = bytearray()
    cursor = 0
    def length(n):
        nonlocal cursor
        if n == 15:
            while True:
                value = src[cursor]
                cursor += 1
                n += value
                if value < 255:
                    break
        return n
    while cursor < len(src):
        token = src[cursor]
        cursor += 1
        literal = length(token >> 4)
        data.extend(src[cursor:cursor+literal])
        cursor += literal
        if cursor == len(src):
            break
        stride = int.from_bytes(src[cursor:cursor+2], "little")
        cursor += 2
        count = length(token & 15) + 4
        if not 0 < stride <= len(data) or len(data) + count > expected:
            raise ValueError("Invalid LZ4 match in the stock package")
        chunk = data[-stride:] if stride <= count else data[len(data)-stride:len(data)-stride+count]
        data.extend((chunk * ((count+len(chunk)-1)//len(chunk)))[:count])
    if len(data) != expected:
        raise ValueError("Unexpected LZ4 block size")
    return data


def _varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        part = data[pos]
        pos += 1
        value |= (part & 127) << shift
        if part < 128:
            return value, pos
    raise ValueError("Invalid config varint")


def _fields(data, pos, end):
    while pos < end:
        tag, pos = _varint(data, pos)
        if tag & 7 == 2:
            size, pos = _varint(data, pos)
            yield tag >> 3, pos, pos+size
            pos += size
        elif tag & 7 == 0:
            value, pos = _varint(data, pos)
            yield tag >> 3, value, None
        else:
            raise ValueError("Unsupported field in the selected native config row")



def _field_prefix(field, size):
    prefix = bytearray((field << 3 | 2,))
    while size >= 128:
        prefix.append((size & 127) | 128)
        size >>= 7
    prefix.append(size)
    return prefix


def _replace_field(data, field, begin, end, payload):
    before = _field_prefix(field, end - begin)
    start = begin - len(before)
    if data[start:begin] != before:
        raise ValueError("Unexpected native icon field prefix")
    data[start:end] = _field_prefix(field, len(payload)) + payload


def _edit_icons(node, offset, size, replacements):
    if struct.unpack_from("<I", node, offset-4)[0] != size:
        raise ValueError("Unexpected UI TextAsset length")
    sheet = bytearray(node[offset:offset+size])
    group_begin, group_end = next((a,b) for field,a,b in _fields(sheet,0,len(sheet)) if field == 1)
    group = bytearray(sheet[group_begin:group_end])
    seen = set()
    # Reverse traversal keeps the original offsets valid as individual rows resize.
    for field, left, right in reversed(list(_fields(group,0,len(group)))):
        if field != 1 or right is None:
            continue
        row = bytearray(group[left:right])
        ident = next(_fields(row,0,len(row)))
        if ident[0] != 1 or ident[2] is not None or ident[1] not in replacements:
            continue
        item = ident[1]
        if item in seen:
            raise ValueError("Duplicate native icon row")
        seen.add(item)
        expected, icons = replacements[item]
        slots = [(a,b) for number,a,b in _fields(row,0,len(row)) if number == 2]
        if tuple(row[a:b] for a,b in slots) != expected:
            raise ValueError("Unexpected stock icon paths")
        for (a,b), path in reversed(list(zip(slots,icons))):
            if row[a:b] != path:
                _replace_field(row,2,a,b,path)
        _replace_field(group,1,left,right,row)
    if seen != replacements.keys():
        raise ValueError("Missing native icon row")
    _replace_field(sheet,1,group_begin,group_end,group)
    # Reserve the unused bytes in a length-delimited unknown protobuf field.
    # This keeps all Unity object sizes/offsets intact and the table parseable.
    remaining = size - len(sheet)
    if remaining > 0:
        field = b"\x82\xb5\x18"  # length-delimited field 50000
        for size_bytes in (1, 2, 3):
            payload_size = remaining - len(field) - size_bytes
            if payload_size < 0:
                break
            prefix = _field_prefix(1, payload_size)[1:]
            if len(prefix) == size_bytes:
                sheet.extend(field + prefix + bytes(payload_size))
                break
    if len(sheet) != size:
        raise ValueError("Item icon changes must preserve the Unity TextAsset size")
    node[offset:offset+size] = sheet


def _open_rotating_abyss(node, dungeon_sheet, abyss_sheet):
    def groups(sheet):
        offset, size = sheet
        if struct.unpack_from("<I", node, offset - 4)[0] != size:
            raise ValueError("Unexpected Abyss or Dungeon TextAsset length")
        return {field: (a, b) for field, a, b in _fields(node, offset, offset + size)}

    def rows(group):
        return ((a, b) for field, a, b in _fields(node, *group) if field == 1)

    def clear_id(begin, end, value):
        # Keep Unity's serialized object offsets. Protobuf varints have variable width.
        decoded, stop = _varint(node, begin)
        if decoded != value or stop != end:
            raise ValueError("Unexpected Abyss prerequisite encoding")
        node[begin:end] = b"\x80" * (end - begin - 1) + b"\x00"

    abyss = groups(abyss_sheet)
    rotating_groups = set()
    for left, right in rows(abyss[1]):
        season = {field: value for field, value, _ in _fields(node, left, right)}
        if 2 not in season or 3 not in season:
            continue
        rotating_groups.add(season[4])
        if season.get(7):
            # unlock_dungeon_i_d is the final (seventh) field of AbyssSeasonConfigure.
            width = (season[7].bit_length() + 6) // 7
            if node[right - width - 1] != 7 << 3:
                raise ValueError("Unexpected Abyss season prerequisite")
            clear_id(right - width, right, season[7])

    rotating_stages = set()
    for left, right in rows(abyss[2]):
        for field, a, b in _fields(node, left, right):
            if field == 1 and a not in rotating_groups:
                break
            if field == 2:
                rotating_stages.add(next(value for n, value, _ in _fields(node, a, b) if n == 3))

    seen = set()
    for left, right in rows(groups(dungeon_sheet)[1]):
        tag, pos = _varint(node, left)
        dungeon_id, pos = _varint(node, pos)
        if tag != 8 or dungeon_id not in rotating_stages:
            continue
        seen.add(dungeon_id)
        tag, pos = _varint(node, pos)
        if tag == 2 << 3:
            previous, end = _varint(node, pos)
            if previous not in rotating_stages:
                raise ValueError("Unexpected rotating area prerequisite")
            clear_id(pos, end, previous)
    if not rotating_stages or seen != rotating_stages:
        raise ValueError("Rotating Abyss areas missing from Dungeon TextAsset")


def edit_dates(node, sheets, sheet, group, start_field, rows, *, allow_undated=False):
    offset, size = sheets[sheet]
    if struct.unpack_from("<I", node, offset-4)[0] != size:
        raise ValueError("Unexpected TextAsset length")
    for number, begin, end in _fields(node, offset, offset+size):
        if number != group:
            continue
        for _, a, b in _fields(node, begin, end):
            values = {field: (v, stop) for field, v, stop in _fields(node, a, b)}
            ident = values[1][0]
            if ident not in rows:
                continue
            if allow_undated and start_field not in values and start_field+1 not in values:
                continue
            for field, text in enumerate(rows[ident], start_field):
                i,j = values[field]
                if j-i != 19:
                    raise ValueError("Unexpected native date width")
                node[i:j] = text.encode("ascii")


def _stage_dates(node, config, sheets):
    interval = (config["opens_at"], config["closes_at"])
    theme = 25 if config["theme"] == 2 else config["theme"]  # first Halloween edition has no native dates.
    if sheets is SHEETS_NOVEMBER or sheets is SHEETS_EVENING:
        theme=NOVEMBER_THEME_ROWS.get(theme,theme)
    if {260326150,260815150}.intersection(config["activities"]):
        edit_dates(node, sheets, "NPC", 1, 4, {10301: interval})
    if KOI in config["activities"]:
        edit_dates(node, sheets, "ActivityJinli", 1, 2, {KOI: (koi_deadline(*interval),)})
    selected_shows = set(config["activities"]).intersection(photo_editions())
    if selected_shows:
        edit_dates(node, sheets, "ActivityFashionShow", 1, 2,
                   {aid: (photo_deadline(aid,*interval),) for aid in selected_shows})
    edit_dates(node, sheets, "Scene", 4, 3, {i: interval if i == theme else (OFF_START, OFF_END) for i in range(3,59)})
    selected = set(config["activities"])
    controlled = controlled_activities(selected)
    edit_dates(node, sheets, "SeasonalMiniGames", 1, 2, {i: interval if i == config["arcade"] else (OFF_START, OFF_END)
                                                  for i in range(12000,12004)})
    return {i: interval if i in selected else (OFF_START, OFF_END) for i in controlled}


def rotating_themes(windows, now, bundle):
    if bundle not in (NOVEMBER_BUNDLE, EVENING_BUNDLE):
        return windows
    # A few late themed editions reuse an earlier native row with the same prefab.
    # When two logical rows target that slot, keep the active or nearest upcoming dates.
    candidates = {}
    for key, interval in windows.items():
        native = NOVEMBER_THEME_ROWS.get(key, key)
        candidates.setdefault(native, []).append(interval)
    selected = {}
    for key, intervals in candidates.items():
        active = [value for value in intervals if value[0] <= now <= value[1]]
        future = [value for value in intervals if value[0] > now]
        selected[key] = max(active) if active else min(future) if future else max(intervals)
    return selected


def _calendar_dates(node, config, sheets):
    from battle_pass_assets import apply as pass_dates

    activity_dates = dict(config.get("rotation_activities", {}))
    if "theme" in config:
        activity_dates.update(_stage_dates(node, config, sheets))
    else:
        if config.get("rotation_themes"):
            edit_dates(node, sheets, "Scene", 4, 3, config["rotation_themes"])
        if config.get("rotation_arcades"):
            edit_dates(node, sheets, "SeasonalMiniGames", 1, 2, config["rotation_arcades"])
    if "rotation_festival" in config and not {260326150, 260815150}.intersection(config.get("activities", [])):
        edit_dates(node, sheets, "NPC", 1, 4, {10301: config["rotation_festival"]})
    permanent = config.get("permanent_activities")
    if permanent:
        from realm_permanent_events import WINDOW
        activity_dates.update(permanent)
        edit_dates(node, sheets, "NPC", 1, 4, {10301: WINDOW})
        edit_dates(node, sheets, "ActivityJinli", 1, 2, {KOI: (WINDOW[1],)})
    activity_dates.update(config.get("permanent_wheels", {}))
    if activity_dates:
        edit_dates(node, sheets, "Activity", 1, 3, activity_dates, allow_undated=bool(permanent))
        pass_dates(node, sheets, activity_dates)
    photos = {aid: (photo_deadline(aid, *window),) for aid, window in activity_dates.items()
              if aid in photo_editions() and window != (OFF_START, OFF_END)
              and (permanent or aid not in config.get("activities", ()))}
    if photos:
        edit_dates(node, sheets, "ActivityFashionShow", 1, 2, photos)


def _open_recruit_dates(node):
    from realm_event_cycles import POOL_WINDOW
    from realm_gacha import available

    marker = struct.pack("<I", 5) + b"Gacha" + bytes(3)
    offset = node.index(marker) + len(marker)
    if node.find(marker, offset) >= 0:
        raise ValueError("Ambiguous native Gacha TextAsset")
    length, = struct.unpack_from("<I", node, offset)
    keys = {row["id"] for row in available()} | {9000, 9001}
    edit_dates(node, {"Gacha": (offset + 4, length)}, "Gacha", 1, 3,
               dict.fromkeys(keys, POOL_WINDOW), allow_undated=True)


def updated_bundle(blob, config):
    digest = hashlib.md5(blob).hexdigest()
    layout = KNOWN_BUNDLES.get(digest)
    if layout is None:
        raise ValueError("Unexpected national config bundle")
    header = blob.index(b"\0",blob.index(b"\0",12)+1)+1
    size, packed, size_info, flags = struct.unpack_from(">QIII",blob,header)
    if size != len(blob) or flags != 0x243:
        raise ValueError("Unexpected UnityFS data layout")
    start_info = (header+20+15)&~15
    info = _lz4(blob[start_info:start_info+packed], size_info)
    n, = struct.unpack_from(">I", info,16)
    cursor = (start_info+packed+15)&~15
    chunks, node = [], bytearray()
    for i in range(n):
        size, length, mode = struct.unpack_from(">IIH",info,20+10*i)
        raw = blob[cursor:cursor+length]
        if mode not in (0,2,3):
            raise ValueError("Unexpected stock compression")
        node.extend(_lz4(raw,size) if mode else raw)
        chunks.append((size,raw))
        cursor += length
    if cursor != len(blob):
        raise ValueError("Invalid UnityFS data end")
    original = bytes(node)
    # The same GlobalConfig row is present once in each digest-pinned PC bundle.
    stock_row = b"\x08\x0b\x12\x13Player_Friend_Count\x1a\x03200"
    field = node.index(stock_row) + len(stock_row) - 3
    encoded_limit = str(FRIEND_LIMIT).encode("ascii")
    if len(encoded_limit) != 3:
        raise ValueError("Friend limit would change the serialized GlobalConfig row width")
    node[field:field+3] = encoded_limit
    if digest in ABYSS_SHEETS:
        _open_rotating_abyss(node, *ABYSS_SHEETS[digest])
    if digest in ITEM_ICON_SHEETS:
        _edit_icons(node, *ITEM_ICON_SHEETS[digest], item_icon_replacements(digest))
    if layout[0]:
        _calendar_dates(node, config, layout[0])
        if config.get("permanent_recruit"):
            _open_recruit_dates(node)
    if config.get("activity_mode") == "permanent" and not config.get("permanent_recruit"):
        # Locate the original TextAsset in a digest-pinned bundle, including older editions
        # whose card catalog contains fewer banners. Undated base banners are already open.
        from realm_permanent_events import WINDOW
        from realm_gacha import available
        def table_bounds(name):
            marker = struct.pack("<I", len(name)) + name.encode("ascii") + bytes((-len(name)) % 4)
            pos = node.index(marker) + len(marker)
            if node.find(marker, pos) >= 0:
                raise ValueError("Ambiguous native " + name + " TextAsset")
            length, = struct.unpack_from("<I", node, pos)
            return pos+4, length
        if digest in (STEAM_BUNDLE, STEAM_NOVEMBER_BUNDLE):
            from realm_permanent_events import STEAM_SHARED
            from realm_steam_recruit import catalog
            early, featured, _ = catalog()
            ids = early if digest == STEAM_BUNDLE else early.union(featured)
            dates = {aid: window for aid,window in config.get("permanent_activities",{}).items() if aid in STEAM_SHARED}
            edit_dates(node, {"Activity":table_bounds("Activity")}, "Activity", 1, 3, dates, allow_undated=True)
        else:
            ids = {r["id"] for r in available()} | {9000,9001}
        edit_dates(node, {"Gacha":table_bounds("Gacha")}, "Gacha", 1, 3, {aid:WINDOW for aid in ids}, allow_undated=True)
    if layout[0] and config.get("blessings"):
        from realm_blessings import dates
        edit_dates(node,layout[0],"BlessingTree",1,2,{row["id"]:dates(row) if row["enabled"] else (OFF_START,OFF_END)
                    for row in config["blessings"]})
    from hidden_character_assets import apply as restore_characters
    restore_characters(node)
    blocks = []
    offset = 0
    for i,(size,raw) in enumerate(chunks):
        if original[offset:offset+size] != node[offset:offset+size]:
            raw = node[offset:offset+size]
            struct.pack_into(">IIH",info,20+10*i,size,size,0)
        blocks.append(raw)
        offset += size
    if offset < len(node):
        directory = 20 + 10*n
        if struct.unpack_from(">IQQ", info, directory) != (1, 0, offset):
            raise ValueError("Unexpected UnityFS serialized file directory")
        struct.pack_into(">Q", info, directory+12, len(node))
        extra = node[offset:]
        info[directory:directory] = struct.pack(">IIH", len(extra), len(extra), 0)
        struct.pack_into(">I", info, 16, n+1)
        blocks.append(extra)
    # Retain compressed payload blocks outside the edited TextAssets.
    start_data = (start_info+len(info)+15)&~15
    output = bytearray(blob[:start_info])
    struct.pack_into(">QIII", output, header, start_data+sum(map(len,blocks)), len(info), len(info), flags&~63)
    output.extend(info)
    output.extend(bytes(start_data-len(output)))
    output.extend(b"".join(blocks))
    return bytes(output), zlib.crc32(node)


def build(manifest, blob, config, patch, prefix):
    from hidden_character_assets import portrait_bundles
    from client_build_catalog import BILIBILI_EVENING, TAPTAP_RESOURCES
    from sprite_manifest import add_bundles, zongzi_wheel_bundle
    bundle, unity_crc = updated_bundle(blob, config)
    artwork = (phone_case_assets.sprite_bundle(), *portrait_bundles())
    if patch in TAPTAP_RESOURCES.patches or patch == BILIBILI_EVENING:
        artwork += (zongzi_wheel_bundle(),)
    manifest, sprites = add_bundles(manifest, patch, artwork)
    digest = hashlib.md5(bundle).hexdigest()
    # The release client uses date-shaped package versions. Keep the native format.
    revision = hashlib.sha256(bundle)
    revision.update(manifest)
    key = revision.hexdigest()
    from hidden_characters import package_version
    version = package_version(key, patch)
    name = f"{prefix}_{version}"
    base_digest=hashlib.md5(blob).hexdigest()
    _,crc,stock_unity_crc=KNOWN_BUNDLES[base_digest]
    old=base_digest.encode()
    if manifest.count(old) != 1 or manifest.count(patch.encode()) != 1:
        raise ValueError("Ambiguous configuration bundle in stock manifest")
    changed = bytearray(manifest.replace(patch.encode(),version.encode()))
    p = changed.index(old)
    if changed[p+32:p+42] != b"\x08\x00"+crc or struct.unpack_from("<I",changed,p-6)[0] != stock_unity_crc:
        raise ValueError("Unexpected stock YooAsset record")
    struct.pack_into("<I",changed,p-6,unity_crc)
    changed[p:p+32] = digest.encode()
    changed[p+34:p+42] = struct.pack("<I",zlib.crc32(bundle)).hex().encode()
    struct.pack_into("<Q",changed,p+42,len(bundle))
    return version, {name+".bytes":bytes(changed),name+".hash":hashlib.md5(changed).hexdigest().encode(),
                     digest+".bundle":bundle, **sprites}
