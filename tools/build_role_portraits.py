"""Pack the restored illustrations at the dimensions used by the retail PC character interface."""
import argparse
import hashlib
from pathlib import Path
import sys
import zlib

from PIL import Image
import UnityPy

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "OverField-Server/app"))
from build_native_sprites import make_bundle
from hidden_characters import PORTRAITS, PORTRAIT_SLOTS
from hidden_character_assets import PORTRAIT_BUNDLE


SLOTS = {
    "full": ("quanshen_01", (4096, 4096)),
    "bar": ("changtiao_01", (518, 260)),
    "face": ("touxiang_256", (256, 256)),
    "vertical": ("shutiao_01", (192, 718)),
    "detail_face": ("jubu_01", (140, 140)),
    "detail_art": ("jubu_02", (140, 140)),
}
PREFIX = "UI_character_15_"
ROOT = "assets/development/arts/ui/atlas/cn/resbundle/texture/role"


def illustration(art, actor, slot, card_alpha):
    source_slot = {"detail_face": "face", "detail_art": "vertical"}.get(slot, slot)
    _, size = SLOTS[slot]
    with Image.open(art / str(actor) / (source_slot + ".png")) as source:
        src_size = SLOTS[source_slot][1]
        density = 1 if source_slot == "full" else 2
        if source.size != tuple(s * density for s in src_size):
            raise ValueError(f"Unexpected illustration dimensions for {actor}/{source_slot}: {source.size}")
        image = source.convert("RGBA")
    if slot == "detail_art":
        # UI's second detail frame is an accessory or costume close-up.
        y = round((image.height - image.width) * 0.62)
        image = image.crop((0, y, image.width, y + image.width))
    image = image.resize(size, Image.Resampling.LANCZOS) if image.size != size else image
    if slot == "bar":
        image.putalpha(card_alpha)
    return image


def verify(data, reference, art, card_alpha):
    """Read back every sprite. Reject changes that would enlarge the cards in the stock client."""
    package = UnityPy.load(data)
    sprites = [obj for obj in package.objects if obj.type.name == "Sprite"]
    container = {(name, pointer.path_id) for name, pointer in package.container.items()}
    if len(sprites) != len(PORTRAITS) * len(SLOTS):
        raise ValueError("Unexpected portrait sprite count")
    for actor in PORTRAITS:
        for offset, slot in enumerate(PORTRAIT_SLOTS):
            suffix, size = SLOTS[slot]
            path = f"{ROOT}/{actor}/{slot}.png"
            obj = next(o for o in sprites if o.path_id == (actor * 10 + offset) * 2 + 1)
            sprite = obj.read()
            # Both objects are addressable under the same native asset path.
            if {(path, obj.path_id), (path, obj.path_id - 1)} - container or sprite.m_Name != slot:
                raise ValueError(f"Invalid portrait asset mapping: {path}")
            tex = sprite.m_RD.texture.read()
            if (tex.m_Width, tex.m_Height) != size or tex.m_Name != slot or sprite.m_RD.texture.path_id != obj.path_id - 1:
                raise ValueError(f"Invalid portrait dimensions or texture link: {path}")
            original = reference[PREFIX + suffix]
            tree = obj.read_typetree()
            for key in ("m_Rect", "m_Border", "m_PixelsToUnits", "m_Pivot", "m_Offset"):
                if tree[key] != original[key]:
                    raise ValueError(f"Invalid retail sprite {key}: {path}")
            expected = dict(original["m_RD"])
            expected["texture"] = tree["m_RD"]["texture"]
            if tree["m_RD"] != expected:
                raise ValueError(f"Invalid texture rectangle, UV or mesh: {path}")
            expected_image = illustration(art, actor, slot, card_alpha)
            if slot == "full":
                # BC3 stores every 4x4 block in 16 bytes, as in the retail full figure.
                import etcpak
                rgba = expected_image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes()
                if tex.m_TextureFormat != 12 or bytes(tex.image_data) != etcpak.compress_bc3(rgba, *size):
                    raise ValueError(f"Invalid full-figure compression: {path}")
            elif tex.image.convert("RGBA").tobytes() != expected_image.tobytes():
                raise ValueError(f"Unexpected picture pixels or retail card alpha: {path}")
    node, = package.file.files.values()
    return zlib.crc32(node.reader.bytes)


def build(template_bundle, art, output):
    native = template_bundle.read_bytes()
    stock = UnityPy.load(native)
    originals = {o.read().m_Name: o for o in stock.objects if o.type.name == "Sprite"}
    card = originals[PREFIX + SLOTS["bar"][0]].read()
    card_alpha = card.m_RD.texture.read().image.getchannel("A")
    source_trees = {PREFIX + suffix: originals[PREFIX + suffix].read_typetree() for suffix, _ in SLOTS.values()}

    def sprites():
        for actor in PORTRAITS:
            for offset, slot in enumerate(PORTRAIT_SLOTS):
                suffix, _ = SLOTS[slot]
                yield (actor * 10 + offset, f"{ROOT}/{actor}/{slot}.png", PREFIX + suffix,
                       illustration(art, actor, slot, card_alpha))

    packed = make_bundle(native, PORTRAIT_BUNDLE.decode(), sprites(), bc3_templates={PREFIX + SLOTS["full"][0]})
    crc = verify(packed, source_trees, art, card_alpha)
    output.write_bytes(packed)
    print(f"Role portraits: {len(packed)} bytes, SHA256 {hashlib.sha256(packed).hexdigest()}, Unity CRC 0x{crc:08x}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template_bundle", type=Path, help="Retail Texture/Character/Character_15 bundle")
    parser.add_argument("art", type=Path, help="Directory containing one folder per character ID")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.template_bundle, args.art, args.output)
