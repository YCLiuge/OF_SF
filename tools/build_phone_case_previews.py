"""Build the realm's missing phone thumbnails from the corresponding installed PC models.

This offline build tool requires UnityPy, Pillow and NumPy. The game service
serves the finished sprite bundle without any of these build dependencies.
"""
import argparse
from copy import copy, deepcopy
import hashlib
from pathlib import Path
import struct

import numpy as np
from PIL import Image
import UnityPy
from UnityPy.helpers.MeshHelper import MeshHandler

from check_axe_assets import Assets, HASH, PREFIX, bundle_table
from client_build_catalog import BUILD, TAPTAP_RESOURCES
from phone_case_assets import BUNDLE_SHA

PREFABS = ("WhiteBluePhone", "Mobile_phone", "WhitePinkPhone", "BlackPinkPhone",
           *(f"PhoneCase_{group}_{variant}" for group in "abcd" for variant in "abcd"))
NAME = "of_phone_case_previews.bundle"


def case_mesh(obj):
    components = {part.component.type.name: part.component for part in obj.m_Component}
    if "MeshFilter" in components:
        mesh = components["MeshFilter"].read().m_Mesh.read()
        material, = components["MeshRenderer"].read().m_Materials
        texture = dict(material.read().m_SavedProperties.m_TexEnvs)["_BaseMap"].m_Texture.read()
        yield mesh, texture.image.convert("RGB")
    for child in components["Transform"].read().m_Children:
        yield from case_mesh(child.read().m_GameObject.read())


def render(mesh, texture):
    data = MeshHandler(mesh)
    data.process()
    vertices = np.asarray(data.m_Vertices)
    uv = np.asarray(data.m_UV0)
    vertices = vertices - (vertices.min(axis=0) + vertices.max(axis=0)) / 2
    # A slightly turned back view shows both the artwork and the depth of the case.
    x, y, z = vertices.T
    coords = np.column_stack((x + 0.32*z + 0.15*y, -y + 0.07*z, -z + 0.32*x))
    coords[:, :2] *= 224 / np.ptp(coords[:, :2], axis=0).max()
    coords[:, :2] += 128
    colors = np.asarray(texture)
    pixels = np.zeros((256, 256, 4), dtype=np.uint8)
    depth = np.full((256, 256), -np.inf)
    for triangles in data.get_triangles():
        for triangle in triangles:
            triangle = list(triangle)
            a, b, c = coords[triangle]
            left, top = np.floor(np.minimum(np.minimum(a,b),c)[:2]).astype(int).clip(0,255)
            right, bottom = np.ceil(np.maximum(np.maximum(a,b),c)[:2]).astype(int).clip(0,255)
            col, row = np.meshgrid(np.arange(left,right+1)+0.5, np.arange(top,bottom+1)+0.5)
            ab, ac = b-a, c-a
            area = ab[0]*ac[1] - ab[1]*ac[0]
            if abs(area) < 1e-8:
                continue
            off_x, off_y = col-a[0], row-a[1]
            u = (off_x*ac[1] - off_y*ac[0]) / area
            v = (ab[0]*off_y - ab[1]*off_x) / area
            z = a[2] + u*ab[2] + v*ac[2]
            target = np.s_[top:bottom+1,left:right+1]
            visible = (u >= 0) & (v >= 0) & (u+v <= 1) & (z > depth[target])
            if not visible.any():
                continue
            t0,t1,t2 = uv[triangle]
            tex = t0 + u[visible,None]*(t1-t0) + v[visible,None]*(t2-t0)
            tx = (tex[:,0] % 1 * texture.width).astype(int)
            ty = ((1 - tex[:,1]) % 1 * texture.height).astype(int)
            pixels[target][visible,:3] = colors[ty,tx]
            pixels[target][visible,3] = 255
            depth[target][visible] = z[visible]
    return Image.fromarray(pixels)


def make_bundle(stock_icons, images):
    env = UnityPy.load(stock_icons)
    archive = env.file
    serial, = env.assets
    objects = list(serial.objects.values())
    index, = [o for o in objects if o.type.name == "AssetBundle"]
    original = {o.type.name:o for o in objects if o.type.name in ("Sprite","Texture2D") and o.read().m_Name == "shoujike_6"}
    templates = {kind: obj.read_typetree() for kind,obj in original.items()}
    header = index.read_typetree()
    header.update(m_Name=NAME, m_AssetBundleName=NAME, m_PreloadTable=[], m_Container=[])
    serial.objects.clear()
    serial.objects[index.path_id] = index
    for item, image in images.items():
        name = str(item)
        path = f"assets/development/arts/ui/atlas/cn/resbundle/texture/case/{name}.png"
        first = len(header["m_PreloadTable"])
        texture_id = item * 2
        for kind, ident in (("Texture2D", texture_id), ("Sprite", texture_id+1)):
            obj = copy(original[kind])
            obj.path_id = ident
            tree = deepcopy(templates[kind])
            tree["m_Name"] = name
            guid = struct.unpack("<4I",hashlib.md5(path.encode()).digest())
            if kind == "Texture2D":
                rgba = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes()
                tree.update(m_TextureFormat=4, m_MipCount=1, m_CompleteImageSize=len(rgba))
                tree["image data"] = rgba
                tree["m_StreamData"] = {"offset":0,"size":0,"path":""}
                if "m_OriginalAssetGuid" in tree:
                    tree["m_OriginalAssetGuid"] = dict(zip(tree["m_OriginalAssetGuid"],guid))
            else:
                tree["m_RD"]["texture"]["m_PathID"] = texture_id
                tree["m_RenderDataKey"] = (dict(zip(tree["m_RenderDataKey"][0],guid)),21300000)
            obj.save_typetree(tree)
            serial.objects[ident] = obj
            pointer = {"m_FileID":0,"m_PathID":ident}
            header["m_PreloadTable"].append(pointer)
            header["m_Container"].append((path, {"preloadIndex":first,"preloadSize":2,"asset":pointer}))
    index.save_typetree(header)
    # The new bundle has inline textures and its own archive identifier, so both
    # original sprites may remain loaded beside the new previews.
    archive.files = {"CAB-" + hashlib.md5(NAME.encode()).hexdigest(): serial}
    return archive.save(packer="lz4")


def build(client, output):
    mount = Assets(client)
    # Both November 25 releases retain the same five model and thumbnail bundles as November 7.
    if mount.build != BUILD or mount.patch not in TAPTAP_RESOURCES.patches:
        raise ValueError("Use a verified November TapTap PC resource release to build the previews")
    with mount.open_stock(f"{PREFIX}_{mount.patch}.bytes") as stream:
        manifest = stream.read()
    bundles = bundle_table(manifest,len(list(HASH.finditer(manifest))))
    models, = [r for r in bundles if r.name.endswith("asset_phonecases.bundle")]
    icons, = [r for r in bundles if r.name.endswith("texture_item_shoujike.bundle")]
    env = UnityPy.Environment()
    for row in [models, *(bundles[i] for i in models.dependencies if "model_item_" in bundles[i].name)]:
        with mount.open_stock(row.digest+".bundle") as stream:
            env.load_file(stream.read())
    prefabs = {Path(k).stem:v for k,v in env.container.items() if k.endswith(".prefab")}
    images = {}
    for idx,name in enumerate(PREFABS):
        if idx in (6,12):  # The original case thumbnails already ship with the client.
            continue
        (mesh,texture), = case_mesh(prefabs[name.lower()].read())
        images[7000+idx] = render(mesh,texture)
    with mount.open_stock(icons.digest+".bundle") as stream:
        bundle = make_bundle(stream.read(), images)
    if hashlib.sha256(bundle).hexdigest() != BUNDLE_SHA:
        raise ValueError("Phone previews differ from the verified build")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(bundle)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("client", type=Path)
    cli.add_argument("output", type=Path)
    args = cli.parse_args()
    build(args.client,args.output)
