"""Build an independent sprite bundle from the installed rectangular PC sprite templates."""
from copy import copy
import hashlib
import struct

from PIL import Image
import UnityPy


def make_bundle(stock_icons, bundle_name, sprites, *, bc3_templates=()):
    """Clone native rectangular sprite geometry; keep an independent archive with inline textures."""
    env = UnityPy.load(stock_icons)
    archive = env.file
    serial, = env.assets
    objects = list(serial.objects.values())
    index, = [o for o in objects if o.type.name == "AssetBundle"]
    originals = {(o.type.name, o.read().m_Name): o for o in objects if o.type.name in ("Sprite", "Texture2D")}
    header = index.read_typetree()
    header.update(m_Name=bundle_name, m_AssetBundleName=bundle_name, m_PreloadTable=[], m_Container=[])
    serial.objects.clear()
    serial.objects[index.path_id] = index
    for item, path, template, image in sprites:
        name = path.rsplit("/", 1)[1][:-4]
        first = len(header["m_PreloadTable"])
        texture_id = item * 2
        for kind, ident in (("Texture2D", texture_id), ("Sprite", texture_id+1)):
            source = originals[(kind, template)]
            obj = copy(source)
            obj.path_id = ident
            tree = source.read_typetree()
            tree["m_Name"] = name
            guid = struct.unpack("<4I",hashlib.md5(path.encode()).digest())
            if kind == "Texture2D":
                if image.size != (tree["m_Width"], tree["m_Height"]):
                    raise ValueError(f"Mismatched retail texture dimensions for {template}")
                rgba = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes()
                texture_format = 4
                if template in bc3_templates:
                    import etcpak
                    if tree["m_TextureFormat"] != 12:
                        raise ValueError(f"Expected a retail DXT5 texture for {template}")
                    rgba = etcpak.compress_bc3(rgba, image.width, image.height)
                    texture_format = 12
                tree.update(m_TextureFormat=texture_format, m_MipCount=1, m_CompleteImageSize=len(rgba))
                tree["image data"] = rgba
                tree["m_StreamData"] = {"offset":0,"size":0,"path":""}
                if "m_OriginalAssetGuid" in tree:
                    tree["m_OriginalAssetGuid"] = dict(zip(tree["m_OriginalAssetGuid"],guid))
            else:
                rect = tree["m_Rect"]
                if image.size != (rect["width"], rect["height"]):
                    raise ValueError(f"Mismatched retail sprite rectangle for {template}")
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
    archive.files = {"CAB-" + hashlib.md5(bundle_name.encode()).hexdigest(): serial}
    return archive.save(packer="lz4")
