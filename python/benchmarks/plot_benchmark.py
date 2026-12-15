"""Draw one report figure from the CSV files local_benchmark.py wrote.

From the python folder, after `uv sync`:

    .venv/bin/python benchmarks/plot_benchmark.py benchmarks/results/<dataset-name>-local

Writes report.png into that folder. Every number comes from comparison.csv; the one thing computed
here is the running total of the last panel, which its axis says.
"""

# matplotlib's own type annotations are incomplete, and most of its calls return what they drew.
# pyright: reportUnknownMemberType=false, reportUnusedCallResult=false

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter

# Colour-blind safe in this order; every mark also has its value written next to it.
COLORS = {
    "original": "#f47230",
    "optimized_no_page_index": "#00b894",
    "optimized": "#257de0",
}
NAMES = {
    "original": "original",
    "optimized_no_page_index": "optimized, no page index",
    "optimized": "optimized",
}
INK, SOFT_INK, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
# Space for labels next to the marks, as a factor of the largest value.
ROOM = 1.22


@dataclass(frozen=True)
class Stat:
    median: float
    low: float
    high: float


class Results:
    """The rows of comparison.csv, by workload, metric and thread count."""

    def __init__(self, folder: Path) -> None:
        with (folder / "comparison.csv").open(newline="") as file:
            self.rows: list[dict[str, str]] = list(csv.DictReader(file))
        with (folder / "environment.csv").open(newline="") as file:
            self.environment: dict[str, str] = {
                row["setting"]: row["value"] for row in csv.DictReader(file)
            }
        self.cores: str = self.environment["cores"]

    def has(self, workload: str, metric: str) -> bool:
        """True if this workload was measured: filter_by_width needs several widths."""
        return any(
            (row["workload"], row["metric"], row["threads"])
            == (workload, metric, self.cores)
            for row in self.rows
        )

    def get(self, workload: str, metric: str, layout: str) -> Stat:
        """Return one cell, measured with all cores."""
        for row in self.rows:
            if (row["workload"], row["metric"]) == (workload, metric) and row[
                "threads"
            ] == self.cores:
                median, low, high = (
                    float(row[f"{layout}_{name}"]) for name in ("median", "min", "max")
                )
                return Stat(median, low, high)
        raise KeyError((workload, metric, layout))


def number(value: float) -> str:
    if value >= 100:
        return f"{value:,.0f}"
    return f"{value:.1f}" if value >= 1 else f"{value:.2f}"


def plain(value: float, _position: int | None = None) -> str:
    return f"{value:g}"


def style(ax: Axes, title: str, label: str, grid: str = "x") -> None:
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold", color=INK)
    ax.set_xlabel(label, color=SOFT_INK)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(AXIS)
    ax.tick_params(colors=SOFT_INK, length=3)
    ax.set_axisbelow(True)
    ax.grid(axis="x" if grid == "x" else "both", color=GRID, linewidth=0.8)


def name_rows(ax: Axes, names: list[str]) -> None:
    ax.set_yticks(range(len(names)), names)
    ax.tick_params(axis="y", labelcolor=INK, length=0)
    ax.set_ylim(len(names) - 0.5, -0.5)  # first row on top


def draw_speedup(ax: Axes, results: Results) -> None:
    tasks = [
        (task, name)
        for task, name in (
            ("filter_by_size", "Filter: size ≥ median"),
            ("filter_by_width", "Filter: width ≥ median"),
            ("filter_then_epoch", "Filter, then read\nthe kept images"),
            ("class_subset_32", "32 images of one class"),
            ("fetch_100_ids", "Fetch 100 ids"),
            ("fetch_1_image", "Fetch 1 image"),
            ("find_duplicates", "Find duplicates (md5)"),
            ("dataset_stats", "Format and size stats"),
            ("random_epoch_read", "Random epoch,\nread only"),
            ("sequential_read_all_images", "Read all in order"),
            ("random_epoch_read_decode_resize", "Random epoch,\n+ decode + resize"),
            ("count_by_label", "Count by label"),
        )
        if results.has(task, "time")
    ]
    ratios = [
        results.get(task, "time", "original").median
        / results.get(task, "time", "optimized").median
        for task, _ in tasks
    ]
    for row, ratio in enumerate(ratios):
        ax.plot([1, ratio], [row, row], color=COLORS["optimized"], linewidth=2)
        ax.plot(ratio, row, "o", color=COLORS["optimized"], markersize=8)
        ax.annotate(
            f"{ratio:.2f}×" if ratio < 2 else f"{ratio:.1f}×",
            (ratio, row),
            xytext=(9 if ratio >= 1 else -9, 0),
            textcoords="offset points",
            ha="left" if ratio >= 1 else "right",
            va="center",
            color=INK,
        )
    ax.axvline(1, color=SOFT_INK, linewidth=1)
    ax.set_xscale("log")
    ax.set_xlim(min(0.33, min(ratios) / 1.5), max(ratios) * 3)
    ticks = [t for t in (0.5, 1, 2, 5, 10, 20, 50, 100, 200) if t <= max(ratios) * 3]
    ax.set_xticks(ticks, [f"{t:g}×" for t in ticks])
    ax.minorticks_off()
    name_rows(ax, [name for _, name in tasks])
    style(ax, "A. Speed-up of optimize()", "original time ÷ optimized time (log scale)")


def draw_epoch(ax: Axes, results: Results) -> None:
    longest = results.get("random_epoch_read_decode_resize", "time", "original").median
    for row, (layout, color) in enumerate(COLORS.items()):
        read = results.get("random_epoch_read", "time", layout)
        total = results.get("random_epoch_read_decode_resize", "time", layout)
        ax.barh(row, read.median, height=0.5, color=color)
        ax.barh(
            row,
            total.median - read.median,
            left=read.median,
            height=0.5,
            color=GRID,
            edgecolor="white",
            linewidth=1.5,
        )
        ax.annotate(
            f"read {number(read.median)}",
            (0, row - 0.25),
            xytext=(0, 3),
            textcoords="offset points",
            color=INK,
        )
        ax.annotate(
            number(total.median),
            (total.median, row),
            xytext=(5, 0),
            textcoords="offset points",
            va="center",
            color=INK,
            fontweight="bold",
        )
    ax.text(
        longest * 0.55, 0, "decode + resize", ha="center", va="center", color=SOFT_INK
    )
    ax.set_xlim(0, longest * ROOM)
    name_rows(ax, list(NAMES.values()))
    style(ax, "B. One whole epoch: decoding dominates", "ms per epoch, 1 process")


def draw_read(ax: Axes, results: Results) -> None:
    largest = 0.0
    for row, (layout, color) in enumerate(COLORS.items()):
        stat = results.get("random_epoch_read", "time", layout)
        largest = max(largest, stat.high)
        ax.barh(
            row,
            stat.median,
            height=0.5,
            color=color,
            xerr=[[stat.median - stat.low], [stat.high - stat.median]],
            error_kw={"ecolor": INK, "elinewidth": 1, "capsize": 3},
        )
        ax.annotate(
            number(stat.median),
            (stat.high, row),
            xytext=(6, 0),
            textcoords="offset points",
            va="center",
            color=INK,
            fontweight="bold",
        )
    ax.set_xlim(0, largest * ROOM)
    name_rows(ax, list(NAMES.values()))
    style(ax, "C. Random read: page index helps most", "ms per epoch, read only")


def draw_http(ax: Axes, results: Results, metric: str, log: bool) -> None:
    tasks = [
        (task, name)
        for task, name in (
            ("filter_by_size", "Filter: size ≥ median"),
            ("class_subset_32", "32 images of one class"),
            ("fetch_100_ids", "Fetch 100 ids"),
            ("fetch_1_image", "Fetch 1 image"),
            ("fetch_batch_of_32", "Fetch batch of 32"),
            ("find_duplicates", "Find duplicates (md5)"),
            ("dataset_stats", "Format and size stats"),
        )
        if results.has(task, metric)
    ]
    largest, smallest = 0.0, float("inf")
    for row, (task, _) in enumerate(tasks):
        for place, (layout, color) in enumerate(COLORS.items()):
            y = row + (place - 1) * 0.25
            value = results.get(task, metric, layout).median
            largest = max(largest, value)
            smallest = min(smallest, value) if value > 0 else smallest
            if log:  # a bar needs a zero, and a log axis has none
                ax.plot(value, y, "o", color=color, markersize=8)
            else:
                ax.barh(y, value, height=0.21, color=color)
            ax.annotate(
                number(value) if log else f"{value:g}",
                (value, y),
                xytext=(8 if log else 4, 0),
                textcoords="offset points",
                va="center",
                color=INK,
                fontsize=9,
            )
    if log:
        ax.set_xscale("log")
        ax.set_xlim(smallest / 2, largest * 4)
        ax.xaxis.set_major_formatter(FuncFormatter(plain))
        ax.minorticks_off()
        style(ax, "D. Data read over HTTP", "MB per query (log scale)")
    else:
        ax.set_xlim(0, largest * ROOM)
        style(ax, "E. Requests over HTTP", "GET requests per query")
    name_rows(ax, [name for _, name in tasks])


def draw_total(ax: Axes, results: Results) -> None:
    epochs = list(range(11))
    before = results.get("random_epoch_read", "time", "original").median
    after = results.get("random_epoch_read", "time", "optimized").median
    rewrite = results.get("run_optimize", "time", "optimized").median
    load = results.get("load_all_to_ram_once", "time", "original").median
    in_ram = results.get("random_epoch_from_ram", "time", "original").median
    lines = [
        ("original", COLORS["original"], 0.0, before),
        ("optimized,\nrewrite included", COLORS["optimized"], rewrite, after),
        ("original, loaded\nto RAM once", SOFT_INK, load, in_ram),
    ]
    for name, color, start, step in lines:
        totals = [(start + step * epoch) / 1000 for epoch in epochs]
        ax.plot(epochs, totals, color=color, linewidth=2)
        ax.annotate(
            f"{name}\n{totals[-1]:.2f} s",
            (epochs[-1], totals[-1]),
            xytext=(6, 0),
            textcoords="offset points",
            va="bottom" if totals[-1] < 0.1 else "center",
            color=INK,
            fontsize=9,
        )
    ax.set_xlim(0, 14.5)
    ax.set_xticks(range(0, 11, 2))
    ax.set_ylim(0, None)
    style(ax, "F. Total read time", "epochs (computed from the medians)", grid="both")
    ax.set_ylabel("seconds", color=SOFT_INK)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="folder with comparison.csv")
    folder = cast(Path, parser.parse_args().folder)
    results = Results(folder)
    env = results.environment

    plt.rcParams.update({"font.size": 10, "axes.titlepad": 10})
    figure = plt.figure(figsize=(17, 9.5))
    figure.subplots_adjust(
        left=0.125, right=0.985, top=0.86, bottom=0.13, wspace=0.5, hspace=0.35
    )
    panels: list[Axes] = [figure.add_subplot(2, 3, place) for place in range(1, 7)]
    draw_speedup(panels[0], results)
    draw_epoch(panels[1], results)
    draw_read(panels[2], results)
    draw_http(panels[3], results, "http_bytes", log=True)
    draw_http(panels[4], results, "http_requests", log=False)
    draw_total(panels[5], results)

    handles = [
        Line2D([], [], marker="s", linestyle="", markersize=9, color=color)
        for color in COLORS.values()
    ]
    figure.legend(
        handles,
        list(NAMES.values()),
        loc="upper center",
        bbox_to_anchor=(0.5, 0.955),
        ncols=3,
        frameon=False,
        fontsize=11,
    )
    dataset = folder.name.removesuffix("-local").replace("-", " ")
    figure.suptitle(
        f"duckroom optimize(): local benchmark on {dataset}",
        y=0.985,
        fontsize=15,
        fontweight="bold",
    )
    figure.supxlabel(
        f"{env['file']}, {int(env['rows']):,} images. {env['cpu']}, {env['cores']} threads, "
        + f"{env['ram_gib']} GiB RAM, file already in the OS cache. DuckDB {env['duckdb']}. "
        + f"Times: median of {env['repeats']} runs, bars in C show min to max.\n"
        + "HTTP: counted by a server on the same machine; it shows how much is read, "
        + "not how fast a network is.",
        y=0.015,
        fontsize=9,
        color=SOFT_INK,
    )
    target = folder / "report.png"
    figure.savefig(target, dpi=200, facecolor="white")
    print("wrote", target)


if __name__ == "__main__":
    main()
