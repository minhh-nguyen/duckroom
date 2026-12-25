"""Record docs/demo-python.mp4: run the README example and draw what it prints.

Run from the repository root, after `make`, with ffmpeg installed and the Oxford-IIIT Pet parquet files in
python/data/timm_oxford-iiit-pet (not in the repository):

    PYTHONPATH=python \
    DUCKROOM_EXTENSION=build/release/extension/duckroom/duckroom.duckdb_extension \
    python/.venv/bin/python docs/demo_python.py

The commands really run, so the video cannot show output the package does not give. It is drawn
with Pillow and not recorded from a terminal, because a terminal cannot show the images.
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "python/data/timm_oxford-iiit-pet"
FONT = "/System/Library/Fonts/Menlo.ttc"  # macOS

# One comment and the statements typed under it.
STEPS: list[tuple[str, list[str]]] = [
    (
        "1. Index the Parquet files once. No image is copied.",
        [
            "import duckroom",
            'images = duckroom.index("pet/data")',
            "images",
        ],
    ),
    (
        "2. Query: Basset Hounds, 400+ px wide and wider than tall",
        [
            'hounds = images.filter(label="basset_hound", min_width=400)',
            'hounds = hounds.where("width > height")',
            "hounds",
        ],
    ),
    (
        "3. Pick four (same seed, same images) and read only their bytes",
        [
            "picked = hounds.sample(4, seed=0)",
            "photos = picked.fetch([0, 1, 2, 3])",
        ],
    ),
    (
        "4. Save them as ordinary image files",
        [
            "from pathlib import Path",
            "for id, data in zip(picked.ids, photos):\n"
            + '    n = Path(f"hound-{id}.jpg").write_bytes(data)\n'
            + '    print(f"hound-{id}.jpg", n, "bytes")\n',
        ],
    ),
]

# 16:9 and wider than a README column: GitHub limits the height of its player, so a taller
# video would not fill the width.
WIDTH, HEIGHT = 1920, 1080
LINE = 36
BACKGROUND = "#1e1e2e"
TEXT, COMMENT, OUTPUT = "#cdd6f4", "#7f849c", "#a6e3a1"


def run(statement: str, namespace: dict[str, object]) -> list[str]:
    """Run one statement as the Python shell would and return the lines it prints."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        exec(compile(statement, "<demo>", "single"), namespace)
    return printed.getvalue().splitlines()


def draw(lines: list[tuple[str, str]], pictures: list[Path]) -> Image.Image:
    """Draw one frame: the text so far on the left, the saved pictures on the right."""
    frame = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    pen = ImageDraw.Draw(frame)
    font = ImageFont.truetype(FONT, 24)
    for number, (text, color) in enumerate(lines):
        pen.text((36, 30 + number * LINE), text, font=font, fill=color)
    for number, path in enumerate(pictures):
        with Image.open(path) as picture:
            thumbnail = ImageOps.fit(picture.convert("RGB"), (360, 270))
        row, column = divmod(number, 2)
        frame.paste(thumbnail, (1140 + column * 378, 270 + row * 288))
    return frame


def main() -> None:
    """Run the steps in an empty folder that holds pet/data, then write the video and its poster."""
    lines: list[tuple[str, str]] = []
    frames: list[Image.Image] = []
    durations: list[int] = []
    namespace: dict[str, object] = {}

    def show(milliseconds: int, pictures: list[Path]) -> None:
        frames.append(draw(lines, pictures))
        durations.append(milliseconds)

    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / "pet").mkdir()
        (Path(folder) / "pet/data").symlink_to(DATA)
        os.chdir(folder)
        for comment, statements in STEPS:
            lines.append((f"# {comment}", COMMENT))
            show(900, [])
            for statement in statements:
                for number, source in enumerate(statement.rstrip().split("\n")):
                    lines.append((("... " if number else ">>> ") + source, TEXT))
                show(700, [])
                output = run(statement, namespace)
                if output:
                    lines.extend((line, OUTPUT) for line in output)
                    show(1200, [])
            lines.append(("", TEXT))
        saved = sorted(Path(folder).glob("hound-*.jpg"))
        _ = lines.pop()
        show(6000, saved)
        os.chdir(ROOT)

    write_video(frames, durations, ROOT / "docs/demo-python.mp4")
    write_poster(frames[-1], ROOT / "docs/demo-python.png")


def write_video(frames: list[Image.Image], durations: list[int], out: Path) -> None:
    """Encode the frames with ffmpeg, each shown for its number of milliseconds."""
    with tempfile.TemporaryDirectory() as folder:
        entries: list[str] = []
        for number, (frame, milliseconds) in enumerate(
            zip(frames, durations, strict=True)
        ):
            frame.save(Path(folder) / f"{number}.png")
            entries.append(f"file '{number}.png'\nduration {milliseconds / 1000}\n")
        # ffmpeg ignores the last duration unless the last file is listed again.
        entries.append(f"file '{len(frames) - 1}.png'\n")
        listing = Path(folder) / "frames.txt"
        _ = listing.write_text("".join(entries))
        command = ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat"]
        command += ["-i", str(listing), "-vf", "fps=10", "-c:v", "libx264"]
        command += ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
        _ = subprocess.run(command, check=True)


def write_poster(last: Image.Image, out: Path) -> None:
    """Save the last frame with a play button: the picture that links to the video."""
    poster = last.copy()
    pen = ImageDraw.Draw(poster)
    x, y = 1509, 150
    pen.ellipse((x - 70, y - 70, x + 70, y + 70), fill=TEXT)
    pen.polygon([(x - 22, y - 36), (x - 22, y + 36), (x + 40, y)], fill=BACKGROUND)
    poster.save(out, optimize=True)


if __name__ == "__main__":
    main()
