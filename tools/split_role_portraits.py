"""Split the immutable restored-portrait source bundle without re-encoding any sprites."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys
import zlib

import UnityPy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OverField-Server/app"))
from hidden_character_assets import PORTRAIT_SHA, portrait_groups
from hidden_characters import PORTRAITS, PORTRAIT_SLOTS

ART_ROOT = "assets/development/arts/ui/atlas/cn/resbundle/"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def path_for(actor, slot):
    return ART_ROOT + f"texture/role/{actor}/{slot}.png"


def container_groups(header, node):
    groups = defaultdict(list)
    for path, item in header["m_Container"]:
        pointer = item["asset"]
        path_id = pointer["m_PathID"]
        require(pointer["m_FileID"] == 0 and path_id in node.objects, f"Unexpected pointer for {path}")
        groups[path].append(item)
    expected = {path_for(actor, slot) for actor in PORTRAITS for slot in PORTRAIT_SLOTS}
    require(groups.keys() == expected, "Unexpected restored portrait address set")
    for path, records in groups.items():
        kinds = [node.objects[item["asset"]["m_PathID"]].type.name for item in records]
        require(kinds == ["Texture2D", "Sprite"], f"Expected the original texture and sprite pair for {path}")
    return groups


def split(original, filename, addresses):
    package = UnityPy.load(original)
    serial, = package.assets
    index, = [obj for obj in serial.objects.values() if obj.type.name == "AssetBundle"]
    header = index.read_typetree()
    originals = container_groups(header, serial)
    require(not header["m_Dependencies"], "Expected the source sprite bundle to be self-contained")
    entries = []
    preload = []
    retained = {index.path_id: index}
    for path in addresses:
        first = len(preload)
        pair = originals[path]
        for record in pair:
            pointer = record["asset"]
            path_id = pointer["m_PathID"]
            require(path_id not in retained, f"Duplicate object {path_id}")
            retained[path_id] = serial.objects[path_id]
            preload.append(pointer)
            entries.append((path, {**record, "preloadIndex": first, "preloadSize": len(pair)}))
    header.update(m_Name=filename, m_AssetBundleName=filename, m_PreloadTable=preload, m_Container=entries)
    index.save_typetree(header)
    serial.objects = retained
    package.file.files = {"CAB-" + hashlib.md5(filename.encode()).hexdigest(): serial}
    return package.file.save(packer="lz4")


def verify(data, source_objects, filename, paths):
    package = UnityPy.load(data)
    serial, = package.assets
    index, = [obj for obj in serial.objects.values() if obj.type.name == "AssetBundle"]
    header = index.read_typetree()
    require(header["m_Name"] == filename and header["m_AssetBundleName"] == filename,
            "Bundle header name differs from logical name")
    require(not header["m_Dependencies"] and {path for path, _ in header["m_Container"]} == set(paths),
            "Bundle contains an unexpected address or dependency")
    require(len(header["m_Container"]) == len(header["m_PreloadTable"]) == len(paths) * 2,
            "Unexpected portrait asset count")
    for offset in range(0, len(header["m_Container"]), 2):
        texture_path, texture = header["m_Container"][offset]
        sprite_path, sprite = header["m_Container"][offset + 1]
        require(texture_path == sprite_path and texture["preloadIndex"] == sprite["preloadIndex"] == offset
                and texture["preloadSize"] == sprite["preloadSize"] == 2,
                f"Unexpected texture and sprite preload pairing: {sprite_path}")
        texture_id, sprite_id = (row["asset"]["m_PathID"] for row in (texture, sprite))
        require(header["m_PreloadTable"][offset:offset + 2] == [texture["asset"], sprite["asset"]],
                f"Missing local preload pointer: {sprite_path}")
        require(serial.objects[sprite_id].read().m_RD.texture.path_id == texture_id,
                f"Sprite no longer points at its native texture: {sprite_path}")
    require(set(serial.objects) == {index.path_id} | {ref["m_PathID"] for ref in header["m_PreloadTable"]},
            "Bundle contains unreferenced objects")
    for path_id, obj in serial.objects.items():
        if path_id != index.path_id:
            require(obj.get_raw_data() == source_objects[path_id].get_raw_data(),
                    f"Repartition changed the texture or sprite contents of object {path_id}")
    return zlib.crc32(serial.reader.bytes)


def build(source, output):
    original = source.read_bytes()
    require(hashlib.sha256(original).hexdigest() == PORTRAIT_SHA, "Unknown combined portrait source")
    output.mkdir(parents=True, exist_ok=True)
    package = UnityPy.load(original)
    serial, = package.assets
    summaries = {}
    for filename, logical_name, paths in portrait_groups():
        addresses = [ART_ROOT + path.decode("ascii").lower() + ".png" for path in paths]
        name = logical_name.decode("ascii")
        data = split(original, name, addresses)
        crc = verify(data, serial.objects, name, addresses)
        target = output / filename
        if target.exists():
            require(target.read_bytes() == data, f"Existing bundle differs: {filename}")
        else:
            with target.open("xb") as stream:
                stream.write(data)
        summaries[filename] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                               "unity_crc": f"{crc:08x}", "addresses": len(addresses)}
    print(json.dumps(summaries, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Existing immutable combined role-portraits.bundle")
    parser.add_argument("output", type=Path, help="Target directory for the split operator bundles")
    args = parser.parse_args()
    build(args.source, args.output)
