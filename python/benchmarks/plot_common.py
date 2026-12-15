"""Colours, names, the reader of the CSV files, and small drawing helpers for the report."""

# matplotlib's own type annotations are incomplete, and most of its calls return what they drew.
# pyright: reportUnknownMemberType=false, reportUnusedCallResult=false

import csv
from dataclasses import dataclass
from pathlib import Path

from matplotlib.axes import Axes

# Colour-blind safe in this order; every mark also has its value written next to it.
COLORS = {
    "original": "#f47230",
    "optimized": "#257de0",
    "index": "#8e44ad",
    "ml": "#333333",
}
NAMES = {
    "original": "original",
    "optimized": "optimized",
    "index": "index",
    "ml": "ML baseline (in RAM)",
}
TASK_NAMES = {
    "filter_by_size": "Filter: size ≥ median",
    "filter_by_width": "Filter: width ≥ median",
    "filter_then_epoch": "Filter, then read\nthe kept images",
    "class_subset_32": "32 images of one class",
    "fetch_100_ids": "Fetch 100 ids",
    "fetch_1_image": "Fetch 1 image",
    "fetch_batch_of_32": "Fetch batch of 32",
    "find_duplicates": "Find duplicates (md5)",
    "dataset_stats": "Format and size stats",
    "random_epoch_read": "Random epoch,\nread only",
    "sequential_read_all_images": "Read all in order",
    "random_epoch_read_decode_resize": "Random epoch,\n+ decode + resize",
    "count_by_label": "Count by label",
}
SPEEDUP_TASKS = tuple(n for n in TASK_NAMES if n != "fetch_batch_of_32")
# A Python list lookup is not a read: leave these out of the ML speed-up panel.
ML_SPEEDUP_SKIP = frozenset({"fetch_100_ids", "fetch_1_image"})
HTTP_TASKS = (
    "filter_by_size",
    "class_subset_32",
    "fetch_100_ids",
    "fetch_1_image",
    "fetch_batch_of_32",
    "find_duplicates",
    "dataset_stats",
)
INK, SOFT_INK, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
ROOM = 1.22  # space for labels next to marks, as a factor of the largest value


@dataclass(frozen=True)
class Stat:
    median: float
    low: float
    high: float


class Results:
    """Rows of comparison.csv by workload, metric and thread count, plus environment.csv."""

    def __init__(self, folder: Path) -> None:
        with (folder / "comparison.csv").open(newline="") as file:
            reader = csv.DictReader(file)
            columns = reader.fieldnames or []
            self.cells: dict[tuple[str, str, str], dict[str, str]] = {
                (row["workload"], row["metric"], row["threads"]): row for row in reader
            }
        with (folder / "environment.csv").open(newline="") as file:
            self.environment: dict[str, str] = {
                row["setting"]: row["value"] for row in csv.DictReader(file)
            }
        self.cores: str = self.environment["cores"]
        self.layouts: list[str] = [
            layout for layout in COLORS if f"{layout}_median" in columns
        ]

    def threads_for(self, layout: str) -> str:
        # DuckDB layouts use all cores; the ML baseline is one Python process.
        return "1" if layout == "ml" else self.cores

    def has(self, workload: str, metric: str) -> bool:
        return (workload, metric, self.cores) in self.cells

    def has_for(self, workload: str, metric: str, layout: str) -> bool:
        row = self.cells.get((workload, metric, self.threads_for(layout)))
        return row is not None and bool(row.get(f"{layout}_median"))

    def get(self, workload: str, metric: str, layout: str) -> Stat:
        row = self.cells.get((workload, metric, self.threads_for(layout)))
        key = f"{layout}_median"
        if row is None or not row.get(key):
            raise KeyError((workload, metric, layout))
        return Stat(
            float(row[key]),
            float(row.get(f"{layout}_min") or row[key]),
            float(row.get(f"{layout}_max") or row[key]),
        )

    def median(self, workload: str, layout: str) -> float:
        """The median time of a workload on a layout."""
        return self.get(workload, "time", layout).median


def number(value: float) -> str:
    if value >= 100:
        return f"{value:,.0f}"
    return f"{value:.1f}" if value >= 1 else f"{value:.2f}"


def plain(value: float, _position: int | None = None) -> str:
    return f"{value:g}"


def label(
    ax: Axes,
    text: str,
    x: float,
    y: float,
    dx: float = 0,
    dy: float = 0,
    *,
    ha: str = "left",
    va: str = "center",
    size: float = 10,
    bold: bool = False,
) -> None:
    ax.annotate(
        text,
        (x, y),
        xytext=(dx, dy),
        textcoords="offset points",
        ha=ha,
        va=va,
        color=INK,
        fontsize=size,
        fontweight="bold" if bold else "normal",
    )


def style(ax: Axes, title: str, text: str, grid: str = "x") -> None:
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold", color=INK)
    ax.set_xlabel(text, color=SOFT_INK)
    ax.spines[["top", "right"]].set_visible(False)
    ax.spines[["left", "bottom"]].set_color(AXIS)
    ax.tick_params(colors=SOFT_INK, length=3)
    ax.set_axisbelow(True)
    ax.grid(axis="x" if grid == "x" else "both", color=GRID, linewidth=0.8)


def name_rows(ax: Axes, names: list[str]) -> None:
    ax.set_yticks(range(len(names)), names)
    ax.tick_params(axis="y", labelcolor=INK, length=0)
    ax.set_ylim(len(names) - 0.5, -0.5)  # first row on top


def layout_rows(ax: Axes, results: Results) -> None:
    """Name each row of a bar panel after its layout."""
    name_rows(ax, [NAMES[layout] for layout in results.layouts])


def measured(
    results: Results, metric: str, names: tuple[str, ...]
) -> list[tuple[str, str]]:
    return [(name, TASK_NAMES[name]) for name in names if results.has(name, metric)]
