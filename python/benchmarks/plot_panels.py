"""The six panels of the report. Each draw_* function fills one matplotlib Axes."""

# pyright: reportUnknownMemberType=false, reportUnusedCallResult=false

from matplotlib.axes import Axes
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter

from benchmarks.plot_common import (
    COLORS,
    GRID,
    HTTP_TASKS,
    INK,
    ML_SPEEDUP_SKIP,
    ROOM,
    SOFT_INK,
    SPEEDUP_TASKS,
    Results,
    label,
    layout_rows,
    measured,
    name_rows,
    number,
    plain,
    style,
)

READ = "random_epoch_read"
DECODE = "random_epoch_read_decode_resize"


def speedups(
    results: Results, tasks: list[tuple[str, str]], series: list[str]
) -> list[tuple[int, list[tuple[str, float]]]]:
    """For each task row, the original time divided by each layout's time."""
    plotted: list[tuple[int, list[tuple[str, float]]]] = []
    for row, (task, _) in enumerate(tasks):
        values: list[tuple[str, float]] = []
        for layout in series:
            if layout == "ml" and task in ML_SPEEDUP_SKIP:
                continue
            if not results.has_for(task, "time", layout):
                continue
            before = results.median(task, "original")
            after = results.median(task, layout)
            if before and after:
                values.append((layout, before / after))
        if values:
            plotted.append((row, values))
    return plotted


def draw_speedup(ax: Axes, results: Results) -> None:
    tasks = measured(results, "time", SPEEDUP_TASKS)
    names = [name for _, name in tasks]
    series = [layout for layout in results.layouts if layout != "original"]
    plotted = speedups(results, tasks, series) if series else []
    ratios = [ratio for _, values in plotted for _, ratio in values]
    if not ratios:
        style(
            ax,
            "A. Speed-up",
            "no second layout measured" if not series else "no comparable times",
        )
        name_rows(ax, names)
        return
    spacing = 0.8 / len(series)
    for row, values in plotted:
        for layout, ratio in values:
            y = row + (series.index(layout) - (len(series) - 1) / 2) * spacing
            ax.plot([1, ratio], [y, y], color=COLORS[layout], linewidth=2)
            ax.plot(ratio, y, "o", color=COLORS[layout], markersize=7)
            text = f"{ratio:.2f}×" if ratio < 2 else f"{ratio:.1f}×"
            side = 1 if ratio >= 1 else -1
            label(
                ax, text, ratio, y, 8 * side, ha="left" if side > 0 else "right", size=8
            )
    ax.axvline(1, color=SOFT_INK, linewidth=1)
    ax.set_xscale("log")
    low, high = min(0.33, min(ratios) / 8), max(ratios) * 3
    ax.set_xlim(low, high)
    ticks = [t for t in (0.2, 1, 5, 20, 100, 500, 2000) if low <= t <= high]
    ax.set_xticks(ticks, [f"{t:g}×" for t in ticks])
    ax.tick_params(axis="x", labelsize=8)
    ax.minorticks_off()
    name_rows(ax, names)
    style(
        ax,
        "A. Speed-up over original",
        "original time ÷ layout time (log scale; >1 is faster)",
    )


def draw_epoch(ax: Axes, results: Results) -> None:
    longest = results.median(DECODE, "original")
    for row, layout in enumerate(results.layouts):
        read, total = results.median(READ, layout), results.median(DECODE, layout)
        ax.barh(row, read, height=0.5, color=COLORS[layout])
        ax.barh(
            row,
            total - read,
            left=read,
            height=0.5,
            color=GRID,
            edgecolor="white",
            linewidth=1.5,
        )
        label(ax, f"read {number(read)}", 0, row - 0.25, 0, 3)
        label(ax, number(total), total, row, 5, bold=True)
    ax.text(
        longest * 0.55, 0, "decode + resize", ha="center", va="center", color=SOFT_INK
    )
    ax.set_xlim(0, longest * ROOM)
    layout_rows(ax, results)
    style(ax, "B. One whole epoch: decoding dominates", "ms per epoch, 1 process")


def draw_read(ax: Axes, results: Results) -> None:
    largest = 0.0
    for row, layout in enumerate(results.layouts):
        stat = results.get(READ, "time", layout)
        largest = max(largest, stat.high)
        ax.barh(
            row,
            stat.median,
            height=0.5,
            color=COLORS[layout],
            xerr=[[stat.median - stat.low], [stat.high - stat.median]],
            error_kw={"ecolor": INK, "elinewidth": 1, "capsize": 3},
        )
        label(ax, number(stat.median), stat.high, row, 6, bold=True)
    ax.set_xlim(0, largest * ROOM)
    layout_rows(ax, results)
    style(ax, "C. Random read, without decoding", "ms per epoch, read only")


def draw_http(ax: Axes, results: Results, metric: str, log: bool) -> None:
    tasks = measured(results, metric, HTTP_TASKS)
    layouts = [
        layout
        for layout in results.layouts
        if any(results.has_for(task, metric, layout) for task, _ in tasks)
    ]
    spacing = 0.7 / max(1, len(layouts))
    largest, smallest = 0.0, float("inf")
    for row, (task, _) in enumerate(tasks):
        for place, layout in enumerate(layouts):
            if not results.has_for(task, metric, layout):
                continue  # not measured for this layout (index over HTTP)
            value = results.get(task, metric, layout).median
            y = row + (place - (len(layouts) - 1) / 2) * spacing
            largest = max(largest, value)
            smallest = min(smallest, value) if value > 0 else smallest
            if log:
                ax.plot(value, y, "o", color=COLORS[layout], markersize=8)
            else:
                ax.barh(y, value, height=spacing * 0.9, color=COLORS[layout])
            text = number(value) if log else f"{value:g}"
            label(ax, text, value, y, 8 if log else 4, size=9)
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


def total_time_lines(results: Results) -> list[tuple[str, str, float, float]]:
    """(name, colour, set-up ms, ms per epoch) of each layout, with its set-up included."""
    lines = [("original", COLORS["original"], 0.0, results.median(READ, "original"))]
    setups = (
        ("optimized", "run_optimize", "optimized, rewrite included"),
        ("index", "run_index", "index, write included"),
        ("ml", "run_ml_load", "ML baseline, load included"),
    )
    for layout, setup, name in setups:
        if layout in results.layouts and results.has_for(setup, "time", layout):
            lines.append(
                (
                    name,
                    COLORS[layout],
                    results.median(setup, layout),
                    results.median(READ, layout),
                )
            )
    return lines


def draw_total(ax: Axes, results: Results) -> None:
    epochs = list(range(11))
    largest = 0.0
    handles: list[Line2D] = []
    legend_names: list[str] = []
    for name, color, start, step in total_time_lines(results):
        totals = [(start + step * epoch) / 1000 for epoch in epochs]
        largest = max(largest, totals[-1])
        ax.plot(epochs, totals, color=color, linewidth=2)
        handles.append(Line2D([], [], color=color, linewidth=2))
        legend_names.append(f"{name}: {totals[-1]:.2f} s")
    ax.legend(
        handles,
        legend_names,
        loc="upper left",
        fontsize=8.5,
        frameon=False,
        labelspacing=0.35,
        handlelength=1.8,
        borderaxespad=0.3,
    )
    ax.set_xlim(0, 10.5)
    ax.set_xticks(range(0, 11, 2))
    ax.set_ylim(0, largest * 1.18 if largest else 1)
    style(ax, "F. Total read time", "epochs (computed from the medians)", grid="both")
    ax.set_ylabel("seconds", color=SOFT_INK)
