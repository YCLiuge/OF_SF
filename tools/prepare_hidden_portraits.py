"""Build double-density native roster portraits from verified game illustrations."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from PIL import Image, ImageDraw, ImageFilter


# Face centre and horizontal field of view, measured on each original canvas.
ART = {
    102003: ("威", 772, 225, 660),
    102004: ("潘恩", 1980, 1240, 930),
    103001: ("帕", 1019, 641, 545),
    202003: ("芥", 791, 350, 690),
    302001: ("卡", 756, 285, 600),
    402001: ("良", 1021, 620, 535),
    403003: ("琪", 985, 649, 535),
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


def horizontal_card(image, face, width):
    # The retail 518×260 sprite draws inside x=14..503, y=2..233.
    # The remaining logical pixels are reserved for its rounded edge and shadow.
    box = (28, 4, 1008, 468)
    size = (box[2] - box[0], box[3] - box[1])
    art = portrait_crop(image, size, face, width, (.68, .39))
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
    for actor, (name, x, y, width) in ART.items():
        folder = output / str(actor)
        folder.mkdir(exist_ok=True, parents=True)
        with Image.open(source / (name + "立绘.png")) as original:
            image = original.convert("RGBA")
        if actor in RESTORE:
            with tempfile.TemporaryDirectory() as temporary:
                image = restore_print(image, executable, Path(temporary))
            x, y, width = x * 2, y * 2, width * 2
        if image.width == image.height and actor != 102004:
            full = image.resize((4096, 4096), RESAMPLE)
        else:
            # The retail full-figure sprites use a 4096² canvas. Dove, Flavoure
            # and El occupy roughly 2700–2920 px vertically, ending near y=3600.
            # The story cutout for Panen has much larger transparent margins.
            figure = image.crop(image.getchannel("A").getbbox())
            scale = min(3200 / figure.width, 2820 / figure.height)
            figure = figure.resize((round(figure.width * scale), round(figure.height * scale)), RESAMPLE)
            full = Image.new("RGBA", (4096, 4096))
            full.alpha_composite(figure, ((full.width - figure.width) // 2, 3600 - figure.height))
        full.save(folder / "full.png")
        horizontal_card(image, (x, y), width).save(folder / "bar.png")
        for key, scale, anchor in (("face", .45, (.5, .47)), ("vertical", .44, (.5, .22))):
            portrait_crop(image, FORMATS[key], (x, y), round(width * scale), anchor).save(folder / (key + ".png"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--restorer", required=True, type=Path,
                        help="Path to the official Real-ESRGAN ncnn 20220424 tool with the anime illustration model")
    args = parser.parse_args()
    prepare(args.source, args.output, args.restorer.resolve())
