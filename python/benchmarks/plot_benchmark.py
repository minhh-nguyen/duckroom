"""Draw report.png from comparison.csv and environment.csv in one results folder.

    .venv/bin/python benchmarks/plot_benchmark.py benchmarks/results/<dataset-name>-local

Every number comes from comparison.csv; the last panel computes a running total from the medians.
The panels are in plot_panels, the colours and the CSV reader in plot_common.
"""

# pyright: reportUnknownMemberType=false, reportUnusedCallResult=false

import argparse
from pathlib import Path
from typing import cast

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.lines import Line2D

from benchmarks.plot_common import COLORS, NAMES, SOFT_INK, Results
from benchmarks.plot_panels import (
    draw_epoch,
    draw_http,
    draw_read,
    draw_speedup,
    draw_total,
)


def footnote(results: Results) -> str:
    """The text under the figure: the machine, the sample and how to read the panels."""
    env = results.environment
    ml_note = (
        f"\nDuckDB layouts run with {env['cores']} threads; ML baseline (PyArrow + Pillow) runs in "
        + "1 Python process with image bytes loaded once into RAM (load time in F); "
        + "HTTP is not measured for ML."
        if "ml" in results.layouts
        else ""
    )
    return (
        f"{env['file']}, {int(env['rows']):,} images. {env['cpu']}, {env['cores']} cores, "
        + f"{env['ram_gib']} GiB RAM, file already in the OS cache. DuckDB {env['duckdb']}. "
        + f"Times: median of {env['repeats']} runs, bars in C show min to max."
        + ml_note
        + "\nHTTP: counted by a server on the same machine; it shows how much is read, "
        + "not how fast a network is."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="folder with comparison.csv")
    folder = cast(Path, parser.parse_args().folder)
    results = Results(folder)

    plt.rcParams.update({"font.size": 10, "axes.titlepad": 10})
    figure = plt.figure(figsize=(18.5, 9.8))
    figure.subplots_adjust(
        left=0.115, right=0.985, top=0.86, bottom=0.14, wspace=0.62, hspace=0.38
    )
    panels: list[Axes] = [figure.add_subplot(2, 3, place) for place in range(1, 7)]
    draw_speedup(panels[0], results)
    draw_epoch(panels[1], results)
    draw_read(panels[2], results)
    draw_http(panels[3], results, "http_bytes", log=True)
    draw_http(panels[4], results, "http_requests", log=False)
    draw_total(panels[5], results)

    figure.legend(
        [
            Line2D([], [], marker="s", linestyle="", markersize=9, color=COLORS[layout])
            for layout in results.layouts
        ],
        [NAMES[layout] for layout in results.layouts],
        loc="upper center",
        bbox_to_anchor=(0.5, 0.955),
        ncols=max(1, len(results.layouts)),
        frameon=False,
        fontsize=11,
    )
    dataset = folder.name.removesuffix("-local").replace("-", " ")
    figure.suptitle(
        f"duckroom local benchmark on {dataset}",
        y=0.985,
        fontsize=15,
        fontweight="bold",
    )
    figure.supxlabel(footnote(results), y=0.012, fontsize=8.5, color=SOFT_INK)
    target = folder / "report.png"
    figure.savefig(target, dpi=200, facecolor="white")
    print("wrote", target)


if __name__ == "__main__":
    main()
