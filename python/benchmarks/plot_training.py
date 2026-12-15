"""Draw report.png from the results of train_in_ram.py.

    PYTHONPATH=. uv run --no-project --with matplotlib python benchmarks/plot_training.py \\
      benchmarks/results/pet-train-in-ram

Every folder gets its own report.png. The numbers come from its summary.csv and environment.csv.
"""

# pyright: reportUnknownMemberType=false, reportUnusedCallResult=false

import argparse
import csv
from pathlib import Path
from typing import cast

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.patches import Rectangle

from benchmarks.plot_common import INK, ROOM, SOFT_INK, label, name_rows, number, style

# Fastest possible reader first, then what people use today, then duckroom.
COLORS = {
    "ram": "#333333",
    "hf": "#f47230",
    "duckroom": "#8e44ad",
    "seek": "#257de0",
}
NAMES = {
    "ram": "all images in RAM",
    "hf": "load_dataset()",
    "duckroom": "duckroom",
    "seek": "page seek (prototype)",
}
Row = dict[str, str]


def read_rows(path: Path) -> list[Row]:
    with path.open(newline="") as file:
        return list(csv.DictReader(file))


def draw_speed(ax: Axes, rows: list[Row], readers: list[str]) -> None:
    """One group of bars per number of workers; a thin line shows min to max."""
    workers = sorted({int(row["workers"]) for row in rows})
    top = max(float(row["max"]) for row in rows)
    cells = {(row["reader"], int(row["workers"])): row for row in rows}
    ticks: list[float] = []
    for group, count in enumerate(workers):
        first = group * (len(readers) + 1)
        ticks.append(first + (len(readers) - 1) / 2)
        for place, reader in enumerate(readers):
            row = cells.get((reader, count))
            if row is None:
                continue
            y, speed = first + place, float(row["images_per_s"])
            low, high = float(row["min"]), float(row["max"])
            ax.barh(y, speed, height=0.82, color=COLORS[reader])
            if high > low:
                ax.plot([low, high], [y, y], color=INK, linewidth=1.2)
            used = int(row["workers_used"])
            note = f"  (only {used} workers)" if used != count else ""
            label(ax, number(speed) + note, max(speed, high), y, dx=5)
    name_rows(ax, [""])
    ax.set_yticks(ticks, [f"{count} workers" for count in workers])
    ax.set_ylim(len(workers) * (len(readers) + 1) - 1.4, -0.6)
    ax.set_xlim(0, top * ROOM)
    style(
        ax, "A. Training speed: decoded images per second", "images/s, more is better"
    )


def draw_cost(
    ax: Axes, rows: list[Row], readers: list[str], column: str, title: str, unit: str
) -> None:
    """One bar per reader. The rows hold each reader once."""
    values = {row["reader"]: float(row[column]) for row in rows}
    name_rows(ax, [NAMES[reader] for reader in readers])
    for y, reader in enumerate(readers):
        ax.barh(y, values[reader], height=0.66, color=COLORS[reader])
        text = "0" if values[reader] == 0 else number(values[reader])
        label(ax, text, values[reader], y, dx=5)
    ax.set_xlim(0, (max(values.values()) or 1) * ROOM)
    style(ax, title, f"{unit}, less is better")


def draw_prepare(ax: Axes, rows: list[Row], readers: list[str]) -> None:
    """Preparation and cleaning, added up: both happen before the first batch."""
    total = [
        {**row, "total": str(float(row["prepare_s"]) + float(row["clean_s"]))}
        for row in rows
    ]
    title = "B. Before training: prepare + clean"
    draw_cost(ax, total, readers, "total", title, "seconds")


def footnote(rows: list[Row], env: dict[str, str]) -> str:
    files = env["files"].split(", ")
    names = files[0] if len(files) == 1 else f"{len(files)} files from {files[0]}"
    lines = [
        f"{names}. {env['dataset_gb']} GB on a machine with {env['ram_gb']} GB RAM; "
        + f"files {env['files_at_start']} when an epoch starts. Images per epoch: "
        + f"{env['sample']}. Median of {env['repeats']} repeats; thin lines show min to max."
    ]
    if int(env["repeats"]) < 3:
        lines.append("Trial run: too few repeats to compare the readers.")
    if env["files_at_start"] == "not in memory" and env["larger_than_ram"] == "no":
        lines.append("Smaller than the RAM: this only imitates a larger dataset.")
    warm = sorted({NAMES[r["reader"]] for r in rows if r.get("pulled_mb") == "0"})
    if warm:
        lines.append(
            f"{', '.join(warm)}: no file data entered memory during the timed epoch, so this "
            + "speed is probably not a cold one."
        )

    if any(row["reader"] == "seek" for row in rows):
        lines.append("Page seek is the prototype of duckroom's read path.")
    return "\n".join(lines)


def draw(folder: Path) -> Path:
    rows = read_rows(folder / "summary.csv")
    env = {
        row["setting"]: row["value"] for row in read_rows(folder / "environment.csv")
    }
    readers = [name for name in NAMES if any(row["reader"] == name for row in rows)]
    most = max(int(row["workers"]) for row in rows)
    last = [row for row in rows if int(row["workers"]) == most]

    plt.rcParams.update({"font.size": 10, "axes.titlepad": 10})
    figure = plt.figure(figsize=(15, 8.6))
    grid = figure.add_gridspec(
        3, 2, left=0.07, right=0.98, top=0.9, bottom=0.2, hspace=0.75, wspace=0.36
    )
    draw_speed(figure.add_subplot(grid[:, 0]), rows, readers)
    draw_prepare(figure.add_subplot(grid[0, 1]), last, readers)
    disk = "C. New files on disk"
    draw_cost(
        figure.add_subplot(grid[1, 1]), last, readers, "extra_disk_mb", disk, "MB"
    )
    memory = f"D. Memory of all processes, {most} workers"
    draw_cost(figure.add_subplot(grid[2, 1]), last, readers, "memory_mb", memory, "MB")

    handles = [Rectangle((0, 0), 1, 1, color=COLORS[name]) for name in readers]
    figure.legend(
        handles,
        [NAMES[name] for name in readers],
        loc="upper left",
        bbox_to_anchor=(0.06, 0.985),
        ncols=len(readers),
        frameon=False,
    )
    figure.text(
        0.07,
        0.125,
        footnote(rows, env),
        va="top",
        color=SOFT_INK,
        fontsize=9,
        wrap=True,
    )
    out = folder / "report.png"
    figure.savefig(out, dpi=140)
    plt.close(figure)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "folders", type=Path, nargs="+", help="folders with summary.csv"
    )
    for folder in cast("list[Path]", parser.parse_args().folders):
        print("wrote", draw(folder))


if __name__ == "__main__":
    main()
