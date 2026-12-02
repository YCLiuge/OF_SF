"""Frame verified character illustrations for the retail portrait slots."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFilter


@dataclass(frozen=True)
class Framing:
    name: str
    source_face: tuple[int, int]
    closeup_width: int
    profile_scale: float
    profile_face: tuple[int, int]
    card_width: int
    card_face_height: float


# The detail view shows a 1920×1080 window of the 4096² sprite. In the
# retail Gazetter sprite the eyes are near (2030, 1304). Set each figure's
# scale in original art pixels and place its face at the indicated canvas point.
# The formation card uses its own field of view and relative face height.
ART = {
    102003: Framing("威", (772, 225), 660, 1.37, (2048, 1336), 790, .57),
    102004: Framing("潘恩", (1980, 1240), 930, 1.04, (2030, 1336), 1120, .55),
    103001: Framing("帕", (1019, 641), 545, 1.80, (2048, 1340), 610, .60),
    202003: Framing("芥", (791, 350), 690, 1.19, (2052, 1322), 880, .57),
    302001: Framing("卡", (756, 285), 600, 1.35, (2035, 1310), 735, .55),
    402001: Framing("良", (1021, 620), 535, 1.86, (2076, 1318), 625, .56),
    403003: Framing("琪", (985, 649), 535, 1.82, (2050, 1338), 615, .59),
}
FORMATS = {"bar": (1036, 520), "vertical": (384, 1436), "face": (512, 512)}
RESTORE = {102003, 202003, 302001}
RESAMPLE = Image.Resampling.LANCZOS
MODEL = "realesrgan-x4plus-anime"
MODEL_DIGESTS = {
    ".bin": "fe01c269cfd10cdef8e018ab66ebe750cf79c7af4d1f9c16c737e1295229bacc",
    ".param": "2b8fb6e0ae4d2d85704ca08c119a2f5ea40add4f2ecd512eb7f4cd44b6127ed4",
}


def restore_print(image, executable, work):
    # These three scans already contain enlarged print/compression artefacts.
    # Work at the underlying scan scale before reconstructing the line work.
    # Preserve the original alpha, especially the fine tips of hair.
    matte = Image.new("RGB", image.size, "white")
    matte.paste(image, mask=image.getchannel("A"))
    reduced = matte.resize((image.width // 2, image.height // 2), RESAMPLE)
    reduced.save(work / "input.png")
    subprocess.run([str(executable), "-i", str(work / "input.png"), "-o", str(work / "output.png"),
                    "-m", str(executable.parent / "models"), "-n", MODEL, "-s", "4", "-t", "256"],
                   cwd=executable.parent, check=True, stdout=subprocess.DEVNULL)
    with Image.open(work / "output.png") as result:
        if result.size != (reduced.width * 4, reduced.height * 4):
            raise ValueError("Restoration produced an unexpected image size")
        enhanced = Image.blend(matte.resize(result.size, RESAMPLE), result.convert("RGB"), .86)
    enhanced.putalpha(image.getchannel("A").resize(enhanced.size, RESAMPLE))
    return enhanced


def portrait_crop(image, size, face, source_width, anchor):
    source_height = round(source_width * size[1] / size[0])
    left = round(face[0] - source_width * anchor[0])
    top = round(face[1] - source_height * anchor[1])
    return image.crop((left, top, left + source_width, top + source_height)).resize(size, RESAMPLE)


def profile_sprite(image, face, scale, target):
    bounds = image.getchannel("A").getbbox()
    figure = image.crop(bounds)
    figure = figure.resize((round(figure.width * scale), round(figure.height * scale)), RESAMPLE)
    origin = (round(target[0] - (face[0] - bounds[0]) * scale),
              round(target[1] - (face[1] - bounds[1]) * scale))
    canvas = Image.new("RGBA", (4096, 4096))
    canvas.alpha_composite(figure, origin)
    return canvas


def horizontal_card(image, face, width, eye_height):
    # The retail 518×260 sprite draws inside x=14..503, y=2..233.
    # The remaining logical pixels are reserved for its rounded edge and shadow.
    box = (28, 4, 1008, 468)
    size = (box[2] - box[0], box[3] - box[1])
    art = portrait_crop(image, size, face, width, (.68, eye_height))
    paper = Image.new("RGBA", size, (249, 249, 249, 255))
    paper.alpha_composite(art)
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=11, fill=255)
    paper.putalpha(mask)
    shadow = Image.new("L", FORMATS["bar"])
    shadow.paste(mask.point(lambda a: a * 82 // 255), (box[0], box[1] + 15))
    card = Image.new("RGBA", shadow.size)
    card.putalpha(shadow.filter(ImageFilter.GaussianBlur(14)))
    card.alpha_composite(paper, box[:2])
    return card


def prepare(source, output, executable):
    records = json.loads(Path(__file__).with_name("hidden-portrait-sources.json").read_text("utf8"))
    for row in records:
        raw = (source / row["file"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("Unexpected source illustration: " + row["file"])
    for suffix, digest in MODEL_DIGESTS.items():
        weights = executable.parent / "models" / (MODEL + suffix)
        if hashlib.sha256(weights.read_bytes()).hexdigest() != digest:
            raise ValueError("Unexpected restoration model: " + weights.name)
    for actor, frame in ART.items():
        folder = output / str(actor)
        folder.mkdir(exist_ok=True, parents=True)
        with Image.open(source / (frame.name + "立绘.png")) as original:
            image = original.convert("RGBA")
        original_width = image.width
        if actor in RESTORE:
            with tempfile.TemporaryDirectory() as temporary:
                image = restore_print(image, executable, Path(temporary))
        density = image.width / original_width
        face = tuple(v * density for v in frame.source_face)
        profile_sprite(image, face, frame.profile_scale / density, frame.profile_face).save(folder / "full.png")
        horizontal_card(image, face, round(frame.card_width * density), frame.card_face_height).save(folder / "bar.png")
        for key, scale, anchor in (("face", .45, (.5, .47)), ("vertical", .44, (.5, .22))):
            crop = portrait_crop(image, FORMATS[key], face, round(frame.closeup_width * density * scale), anchor)
            crop.save(folder / (key + ".png"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--restorer", required=True, type=Path,
                        help="Path to the official Real-ESRGAN ncnn 20220424 tool with the anime illustration model")
    args = parser.parse_args()
    prepare(args.source, args.output, args.restorer.resolve())
