"""Turn the raw measurements into comparison.csv, raw.csv and environment.csv."""

import csv
import os
import platform
import statistics
import subprocess
import time
from collections import defaultdict
from pathlib import Path

import duckdb
import PIL
import pyarrow as pa

from benchmarks.bench_common import (
    BATCH,
    SEED,
    SIZE,
    STATS,
    Raw,
    extension_version,
    fits_in_memory,
)
from benchmarks.bench_dataset import Bench

RAW_HEADER = ["workload", "threads", "layout", "metric", "unit", "repeat", "value"]


def write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    print("wrote", path)


def number(value: float) -> str:
    return f"{value:.1f}" if value >= 1000 else f"{value:.4g}"


def speedup_layout(layouts: tuple[str, ...]) -> str | None:
    if "optimized" in layouts:
        return "optimized"
    return next((layout for layout in layouts if layout != "original"), None)


def summarize(
    raw: Raw, layouts: tuple[str, ...], reference: str | None
) -> list[list[object]]:
    """One row per workload: median, min and max of every layout, and the speed-up."""
    groups: dict[tuple[str, int, str, str], dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for name, threads, layout, metric, unit, _, value in raw:
        groups[name, threads, metric, unit][layout].append(value)
    rows: list[list[object]] = []
    for (name, threads, metric, unit), values in groups.items():
        row: list[object] = [name, threads or "", metric, unit]
        row.append(max(len(v) for v in values.values()))
        for layout in layouts:
            found = values.get(layout)
            row += [number(f(found)) for f in STATS] if found else ["", "", ""]
        before = statistics.median(values.get("original", [0.0]))
        after = statistics.median(values.get(reference, [0.0])) if reference else 0.0
        ratio = before / after if before and after else 0.0
        row.append(f"{ratio:.2f}" if ratio else "")
        rows.append(row)
    return rows


def write_results(
    out: Path, raw: Raw, layouts: tuple[str, ...], with_ml: bool, ml_layout: str
) -> None:
    """Write raw.csv and comparison.csv."""
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "raw.csv", RAW_HEADER, [list(row) for row in raw])
    shown = (*layouts, ml_layout) if with_ml else layouts
    header = ["workload", "threads", "metric", "unit", "repeats"]
    header += [f"{layout}_{s}" for layout in shown for s in ("median", "min", "max")]
    reference = speedup_layout(layouts)
    ratio_column = f"original_over_{reference or 'optimized'}"
    write_csv(
        out / "comparison.csv",
        [*header, ratio_column],
        summarize(raw, shown, reference),
    )


def cpu_name() -> str:
    if platform.system() == "Darwin":
        command = ["sysctl", "-n", "machdep.cpu.brand_string"]
        return subprocess.check_output(command, text=True).strip()
    return platform.processor()


def write_environment(
    out: Path,
    bench: Bench,
    *,
    layouts: tuple[str, ...],
    reps: int,
    rows_per_group: int | None,
    batches: int,
    http_measured: bool,
    ram_measured: bool,
) -> None:
    """Write environment.csv: the machine, the versions and the settings of this run."""
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    no_ram = "no, files larger than half RAM"
    settings: list[tuple[str, object]] = [
        ("date", time.strftime("%Y-%m-%d")),
        ("file", ", ".join(Path(file).name for file in bench.sources)),
        ("rows", bench.rows),
        ("cpu", cpu_name()),
        ("cores", bench.cores),
        ("ram_gib", ram >> 30),
        ("os", platform.platform()),
        ("python", platform.python_version()),
        ("duckdb", duckdb.__version__),
        ("duckroom_extension", os.environ.get("DUCKROOM_EXTENSION") or "installed"),
        ("extension_version", extension_version()),
        ("pyarrow", pa.__version__),
        ("pillow", PIL.__version__),
        ("batch_size", BATCH),
        ("batches_per_epoch", batches),
        ("size_threshold_bytes", bench.size_threshold),
        ("width_threshold", bench.width_threshold or "none"),
        ("class_subset_label", bench.class_value),
        ("decode_size", f"{SIZE}x{SIZE}"),
        ("decode_processes", 1),
        ("row_group_size", rows_per_group or "auto"),
        ("layouts", ",".join(layouts)),
        (
            "ml_baseline",
            (
                "yes, PyArrow + Pillow, bytes in RAM, 1 process"
                if ram_measured
                else no_ram
            ),
        ),
        ("skipped_workloads", ",".join(sorted(bench.skip)) or "none"),
        ("repeats", reps),
        ("seed", SEED),
        (
            "os_page_cache",
            "warm" if fits_in_memory(bench.sources) else "cold, larger than RAM",
        ),
        ("http_measured", "yes" if http_measured else no_ram),
        ("ram_measured", "yes" if ram_measured else no_ram),
    ]
    write_csv(
        out / "environment.csv", ["setting", "value"], [[k, v] for k, v in settings]
    )
