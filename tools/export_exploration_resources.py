"""Rebuild the exploration bag and normal-battle tables from the stock November 7 client."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import UnityPy
from google.protobuf import descriptor_pb2, descriptor_pool, json_format, message_factory

from check_axe_assets import SERVER, PREFIX, bundle_table
from client_build_catalog import PATCH, TAPTAP_RESOURCES


def stock_bundle(data, record):
    digest = record.digest
    package = Path("yoo/DefaultPackage")
    candidates = (data / package / "CacheFiles" / digest[:2] / digest / "__data",
                  data / "StreamingAssets" / package / (digest + ".bundle"),
                  data.parent / ".of-plaza-stock" / (digest + ".bundle"))
    for path in candidates:
        if path.is_file():
            raw = path.read_bytes()
            if len(raw) == record.size and hashlib.md5(raw).hexdigest() == digest:
                return UnityPy.load(raw)
    raise ValueError(f"Missing verified stock bundle {record.name} ({digest})")


def read_config(assets, schema):
    with tempfile.TemporaryDirectory() as work:
        descriptors = Path(work) / "cfg.pb"
        subprocess.run(["protoc", "-I", str(schema.parent), "--descriptor_set_out", str(descriptors),
                        str(schema)], check=True)
        pool = descriptor_pool.DescriptorPool()
        for definition in descriptor_pb2.FileDescriptorSet.FromString(descriptors.read_bytes()).file:
            pool.Add(definition)
    tables = {}
    for obj in assets.objects:
        if obj.type.name != "TextAsset":
            continue
        text = obj.read()
        name = text.m_Name
        if name in ("BattleNormal", "PlayerAbility"):
            message = message_factory.GetMessageClass(pool.FindMessageTypeByName(f"All{name}Datas"))
            raw = text.m_Script
            if isinstance(raw, str):
                raw = raw.encode("utf-8", "surrogateescape")
            tables[name] = json_format.MessageToDict(message.FromString(raw), preserving_proto_field_name=True)
    if tables.keys() != {"BattleNormal", "PlayerAbility"}:
        raise ValueError("The stock configuration bundle lacks the required tables")
    return tables


def monster_nodes(files, names):
    result = defaultdict(set)
    for file in files:
        roots = {ptr.path_id: names[stem] for path, ptr in file.container.items()
                 if (stem := Path(path).stem.lower()) in names}
        if not roots:
            continue
        transforms = {}
        parents = {}
        for obj in file.objects.values():
            if obj.type.name == "Transform":
                node = obj.read()
                transforms[node.m_GameObject.path_id] = obj.path_id
                parents[obj.path_id] = (node.m_Father.path_id, node.m_GameObject.path_id)
        for obj in file.objects.values():
            if obj.type.name != "MonoBehaviour":
                continue
            data = obj.read_typetree()
            units = data.get("MonsterNode", {}).get("UnitConfigs", ())
            if units:
                node = transforms[data["m_GameObject"]["m_PathID"]]
                while node:
                    node, root = parents[node]
                if root in roots:
                    result[roots[root]].update((unit["UnitID"], unit.get("Index", 0))
                                               for unit in units if unit.get("UnitID", 0) > 0)
    return result


def export(client, destination):
    data = client / "launcher_Data"
    manifest = data / "yoo/DefaultPackage/ManifestFiles" / f"{PREFIX}_{PATCH}.bytes"
    raw = manifest.read_bytes()
    stock = TAPTAP_RESOURCES.patches[PATCH]
    if hashlib.sha256(raw).hexdigest() != stock.digest:
        raise ValueError(f"Expected the stock TapTap manifest for {PATCH}")
    bundles = bundle_table(raw, stock.bundle_count)
    config = next(row for row in bundles if row.name.endswith("_pbstaticconfigure.bundle"))
    tables = read_config(stock_bundle(data, config), SERVER / "app/upstream/proto/cfg.proto")
    names = {Path(row["asset_full_name"]).stem.lower(): row["i_d"]
             for row in tables["BattleNormal"]["battle_normal"]["datas"] if row.get("asset_full_name")}
    battles = {}
    for bundle in bundles:
        if bundle.name.startswith("assets_resbundle_level_mission_testscenebattle"):
            battles.update(monster_nodes(stock_bundle(data, bundle).assets, names))
    if set(battles) != set(names.values()):
        raise ValueError("The selected client is missing normal battle prefabs or monster nodes")

    # The verified Windows export uses CRLF. Produce identical bytes on either platform.
    ability = json.dumps(tables["PlayerAbility"], ensure_ascii=False, indent=2).replace("\n", "\r\n") + "\r\n"
    normal = {"normal_battles": {str(key): sorted(value) for key, value in sorted(battles.items())}}
    outputs = {"PlayerAbility.json": ability.encode(),
               "NormalMonsterNodes.json": (json.dumps(normal, separators=(",", ":")) + "\r\n").encode()}
    sources = json.loads((SERVER / "resource-sources.json").read_bytes())["files"]
    for name, content in outputs.items():
        wanted = sources[f"resources/data/{name}"]
        if len(content) != wanted["bytes"] or hashlib.sha256(content).hexdigest() != wanted["sha256"]:
            raise ValueError(f"Rebuilt {name} does not match the pinned resource checksum")
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as work:
        for name, content in outputs.items():
            pending = Path(work) / name
            pending.write_bytes(content)
            os.replace(pending, destination / name)
    print(f"Verified both resource checksums and {len(battles)} normal battles.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client", type=Path, required=True, help="stock TapTap 1.1.12 client directory")
    parser.add_argument("--output", type=Path, default=SERVER / "resources/data")
    args = parser.parse_args()
    export(args.client, args.output)
