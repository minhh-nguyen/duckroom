"""Compare the layouts of a parquet image dataset on this machine.

Layouts: original, optimize() output, the index file duckroom.index() writes, and an ML
baseline. The index layout reads images through DuckDB for now. The ML baseline reads the
original files with PyArrow and Pillow in one Python process, keeps image bytes in RAM, and
runs only when the files fit in half the RAM. Times are local reads with files in the OS
page cache. An HTTP server on this machine counts what DuckDB asks for.

Writes comparison.csv, raw.csv and environment.csv to --out. From the python folder:

    PYTHONPATH=. uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow \\
      --with numpy python benchmarks/local_benchmark.py train.parquet --out results

The work is split over bench_common (helpers), bench_dataset (the layouts and workloads),
bench_http, bench_ml and bench_report (the CSV files).
"""

import argparse
import glob
import os
import random
import tempfile
from pathlib import Path
from typing import cast

from benchmarks.bench_common import (
    ALL_LAYOUTS,
    BATCH,
    ML_LAYOUT,
    SEED,
    WORKLOADS,
    Raw,
    fits_in_memory,
    split_list,
)
from benchmarks.bench_dataset import Bench
from benchmarks.bench_http import measure_http
from benchmarks.bench_ml import measure_ml
from benchmarks.bench_report import write_environment, write_results


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("file", help="parquet file or quoted glob of shards")
    _ = parser.add_argument("--out", type=Path, required=True, help="folder for CSVs")
    _ = parser.add_argument("--reps", type=int, default=10, help="repeats per workload")
    _ = parser.add_argument("--image", default="image.bytes", help="image column")
    _ = parser.add_argument("--label", default="labels", help="label column")
    _ = parser.add_argument("--row-group-size", type=int, default=0, help="row group")
    _ = parser.add_argument(
        "--layouts", default=",".join(ALL_LAYOUTS), help=", ".join(ALL_LAYOUTS)
    )
    _ = parser.add_argument(
        "--skip", default="", help="comma list of workloads to skip"
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    layouts = tuple(split_list(cast(str, args.layouts)))
    if "original" not in layouts or not set(layouts) <= set(ALL_LAYOUTS):
        raise SystemExit(f"bad --layouts; choose from {ALL_LAYOUTS}")
    skip = set(split_list(cast(str, args.skip)))
    unknown = sorted(skip - set(WORKLOADS))
    if unknown:
        raise SystemExit(f"unknown workloads: {unknown}; choose from {WORKLOADS}")
    pattern = os.path.expanduser(cast(str, args.file))
    sources = sorted(glob.glob(pattern))
    if not sources:
        raise SystemExit(f"no file matches {pattern}")
    rows_per_group = cast(int, args.row_group_size) or None
    reps = cast(int, args.reps)
    bench = Bench(sources, cast(str, args.image), cast(str, args.label), layouts, skip)
    bench.choose_workloads()

    ids = list(range(bench.rows))
    random.Random(SEED).shuffle(ids)
    batches = [ids[i : i + BATCH] for i in range(0, bench.rows, BATCH)]

    raw: Raw = []
    with tempfile.TemporaryDirectory() as temporary:
        files, build_rows = bench.build(pattern, Path(temporary), reps, rows_per_group)
        check_rows = bench.check(files)
        raw += build_rows + check_rows + bench.layout_rows(files)
        expected = {
            name: int(value)
            for name, _threads, layout, metric, _unit, _repeat, value in check_rows
            if metric == "result" and layout == "original"
        }
        http_measured = all(fits_in_memory(paths) for paths in files.values())
        if http_measured:
            raw += measure_http(bench, files, batches, bench.cores)
        else:
            print("measure_http skipped: files larger than half the RAM", flush=True)
        raw += bench.measure_time(files, batches, reps)
        ram_measured = fits_in_memory(sources)
        if ram_measured:
            raw += measure_ml(bench, batches, reps, expected)
        else:
            print("ml baseline skipped: files larger than half the RAM", flush=True)

    out = cast(Path, args.out)
    write_results(out, raw, layouts, ram_measured, ML_LAYOUT)
    write_environment(
        out,
        bench,
        layouts=layouts,
        reps=reps,
        rows_per_group=rows_per_group,
        batches=len(batches),
        http_measured=http_measured,
        ram_measured=ram_measured,
    )


if __name__ == "__main__":
    main()
