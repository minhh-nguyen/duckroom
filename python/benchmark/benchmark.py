"""Compare duckroom's in-memory index with querying the original parquet files directly.

"With index" builds duckroom.index() once, then filters and reads images through the
Selection. "Without index" runs SQL with DuckDB on read_parquet() directly, using
image_metadata() to filter and reading image bytes from the original files.

If no dataset is given and none is downloaded in python/data, the script generates a
small synthetic dataset in a temporary folder.
"""

from __future__ import annotations

import argparse
import io
import random
import statistics
import tempfile
import time
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar, cast

import duckdb
import matplotlib.pyplot as plt
import pyarrow as pa
import pyarrow.parquet as pq
from PIL import Image

from duckroom.connection import connect
from duckroom.index import index
from duckroom.source import open_source

T = TypeVar("T")
DEFAULT_DATA = (
    Path(__file__).resolve().parents[1] / "data/timm_oxford-iiit-pet",
    Path(__file__).resolve().parents[1] / "data/uoft-cs_cifar10",
    Path(__file__).resolve().parents[1] / "data/ILSVRC_imagenet-1k",
)


@dataclass(frozen=True)
class Options:
    """Command-line options for the benchmark."""

    dataset: str | None
    rows: int
    batch_size: int
    repeats: int
    single_reads: int
    batches: int
    out: str


@dataclass
class DirectReader:
    """Read images and metadata from the original files with DuckDB, without an index."""

    con: duckdb.DuckDBPyConnection
    files: tuple[str, ...]
    bases: tuple[int, ...]
    image_sql: str

    @classmethod
    def open(cls, path: Path) -> DirectReader:
        """Find the files of a dataset and open a DuckDB connection."""
        con = connect()
        try:
            source = open_source(con, path)
            files = tuple(source.files)
            bases: list[int] = []
            base = 0
            for file in files:
                bases.append(base)
                result = cast(
                    list[tuple[int]],
                    con.execute(
                        "SELECT count(*) FROM read_parquet(?)", [file]
                    ).fetchall(),
                )
                base += result[0][0]
        except Exception:
            con.close()
            raise
        return cls(con, files, tuple(bases), source.image_sql)

    def close(self) -> None:
        """Close the DuckDB connection."""
        self.con.close()

    def filter(self, min_width: int, min_height: int) -> tuple[int, ...]:
        """Return the global ids of images meeting the size conditions."""
        found: list[int] = []
        for number, file in enumerate(self.files):
            result = cast(
                list[tuple[int]],
                self.con.execute(
                    f"""
                    SELECT file_row_number
                    FROM (
                        SELECT file_row_number,
                               image_metadata({self.image_sql}) AS meta
                        FROM read_parquet(?, file_row_number = true)
                    )
                    WHERE meta.width >= ? AND meta.height >= ?
                    ORDER BY file_row_number
                    """,
                    [file, min_width, min_height],
                ).fetchall(),
            )
            base = self.bases[number]
            found.extend(base + row[0] for row in result)
        return tuple(found)

    def fetch(self, ids: Sequence[int]) -> list[bytes]:
        """Return the bytes of these global ids, in this order."""
        by_file: dict[int, list[int]] = {}
        for image in ids:
            number = bisect_right(self.bases, image) - 1
            by_file.setdefault(number, []).append(image - self.bases[number])
        found: dict[int, bytes] = {}
        for number, rows in by_file.items():
            result = cast(
                list[tuple[int, bytes | None]],
                self.con.execute(
                    f"SELECT file_row_number, {self.image_sql} "
                    + "FROM read_parquet(?, file_row_number = true) "
                    + "WHERE file_row_number IN (SELECT unnest(?::BIGINT[]))",
                    [self.files[number], rows],
                ).fetchall(),
            )
            base = self.bases[number]
            for row, data in result:
                if data is not None:
                    found[base + row] = data
        return [found[image] for image in ids]


def parse_args() -> Options:
    """Read the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "dataset",
        nargs="?",
        help="a parquet file or folder; default: a local dataset in python/data, "
        + "or a synthetic one",
    )
    _ = parser.add_argument(
        "--rows",
        type=int,
        default=500,
        help="rows of the synthetic dataset (default: 500)",
    )
    _ = parser.add_argument(
        "--batch-size",
        type=int,
        default=32,
        help="images per random batch (default: 32)",
    )
    _ = parser.add_argument(
        "--repeats", type=int, default=3, help="repeats for filter timings (default: 3)"
    )
    _ = parser.add_argument(
        "--single-reads",
        type=int,
        default=50,
        help="random single images to read (default: 50)",
    )
    _ = parser.add_argument(
        "--batches",
        type=int,
        default=10,
        help="random batches to read (default: 10)",
    )
    _ = parser.add_argument(
        "--out",
        default="benchmark.png",
        help="where to save the chart image (default: benchmark.png)",
    )
    args = parser.parse_args()
    options = Options(
        dataset=cast(str | None, args.dataset),
        rows=cast(int, args.rows),
        batch_size=cast(int, args.batch_size),
        repeats=cast(int, args.repeats),
        single_reads=cast(int, args.single_reads),
        batches=cast(int, args.batches),
        out=cast(str, args.out),
    )
    if (
        min(
            options.rows,
            options.batch_size,
            options.repeats,
            options.single_reads,
            options.batches,
        )
        < 1
    ):
        parser.error(
            "rows, batch-size, repeats, single-reads and batches must be positive"
        )
    return options


def dataset_exists(path: Path) -> bool:
    """Return True if path is a parquet file or a folder with parquet files."""
    if path.is_file():
        return path.suffix == ".parquet"
    return path.is_dir() and any(path.glob("*.parquet"))


def make_synthetic(folder: Path, rows: int) -> Path:
    """Write a small parquet dataset of different-sized JPEGs."""
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / "train-00000-of-00001.parquet"
    rng = random.Random(0)
    blobs: list[bytes] = []
    labels: list[int] = []
    for number in range(rows):
        width = 96 + 16 * (number % 5)
        height = 96 + 16 * ((number // 5) % 5)
        pixels = rng.randbytes(width * height * 3)
        image = Image.frombytes("RGB", (width, height), pixels)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=85)
        blobs.append(buffer.getvalue())
        labels.append(number % 10)
    image_column = pa.StructArray.from_arrays(
        [
            pa.array(blobs, type=pa.binary()),
            pa.array([None] * rows, type=pa.string()),
        ],
        names=["bytes", "path"],
    )
    table = pa.table(
        {"image": image_column, "label": pa.array(labels, type=pa.int64())}
    )
    pq.write_table(table, file, compression="snappy")
    return file


def measure(function: Callable[[], T], repeats: int) -> tuple[float, T]:
    """Run function repeats times; return the median time in ms and the last result."""
    times: list[float] = []
    result: T | None = None
    for _ in range(repeats):
        start = time.perf_counter()
        result = function()
        times.append((time.perf_counter() - start) * 1000.0)
    if result is None:
        raise RuntimeError("measure() needs at least one repeat")
    return statistics.median(times), result


def median_int(table: pa.Table, column: str) -> int:
    """Return the integer median of a nullable integer column, or 0 if it is empty."""
    values = [
        value
        for value in cast(list[int | None], table.column(column).to_pylist())
        if value is not None
    ]
    if not values:
        return 0
    return int(statistics.median(values))


def format_ms(milliseconds: float) -> str:
    """Format a duration in milliseconds."""
    if milliseconds >= 1000:
        return f"{milliseconds / 1000:.2f} s"
    if milliseconds >= 100:
        return f"{milliseconds:.0f} ms"
    if milliseconds >= 10:
        return f"{milliseconds:.1f} ms"
    if milliseconds >= 1:
        return f"{milliseconds:.2f} ms"
    return f"{milliseconds:.3f} ms"


def speedup(with_index_ms: float, without_index_ms: float) -> str:
    """Return how many times faster the indexed version is."""
    if with_index_ms <= 0:
        return "-"
    return f"{without_index_ms / with_index_ms:.1f}x"


def run_benchmark(dataset: Path, options: Options) -> None:
    """Measure filtering and reading with and without the in-memory index."""
    build_ms, selection = measure(lambda: index(dataset), 1)
    cache_ms, cached = measure(lambda: index(dataset), options.repeats)
    if cached is not selection:
        raise RuntimeError("index() did not return the cached selection")
    direct = DirectReader.open(dataset)
    try:
        _ = selection.places  # warm the cached places before read timings
        min_width = median_int(selection.table, "width")
        min_height = median_int(selection.table, "height")
        filter_ms, filtered = measure(
            lambda: selection.filter(min_width=min_width, min_height=min_height),
            options.repeats,
        )
        direct_filter_ms, direct_ids = measure(
            lambda: direct.filter(min_width, min_height), options.repeats
        )
        if tuple(filtered.ids) != direct_ids:
            raise RuntimeError("filtered ids differ between index and direct query")

        chosen = filtered if len(filtered) else selection
        if len(chosen) == 0:
            raise RuntimeError("dataset has no images to read")
        batch_size = min(options.batch_size, len(chosen))
        rng = random.Random(0)

        single_positions = [
            rng.randrange(len(chosen)) for _ in range(options.single_reads)
        ]
        start = time.perf_counter()
        for position in single_positions:
            _ = chosen.fetch([position])
        single_with_ms = (time.perf_counter() - start) * 1000.0 / len(single_positions)
        start = time.perf_counter()
        for position in single_positions:
            _ = direct.fetch([chosen.ids[position]])
        single_without_ms = (
            (time.perf_counter() - start) * 1000.0 / len(single_positions)
        )

        batches = [
            [rng.randrange(len(chosen)) for _ in range(batch_size)]
            for _ in range(options.batches)
        ]
        first_batch = batches[0]
        first_ids = [chosen.ids[position] for position in first_batch]
        if chosen.fetch(first_batch) != direct.fetch(first_ids):
            raise RuntimeError("image bytes differ between index and direct query")

        batch_with_times: list[float] = []
        for batch in batches:
            start = time.perf_counter()
            _ = chosen.fetch(batch)
            batch_with_times.append((time.perf_counter() - start) * 1000.0)
        batch_with_ms = statistics.median(batch_with_times)

        batch_without_times: list[float] = []
        for batch in batches:
            ids = [chosen.ids[position] for position in batch]
            start = time.perf_counter()
            _ = direct.fetch(ids)
            batch_without_times.append((time.perf_counter() - start) * 1000.0)
        batch_without_ms = statistics.median(batch_without_times)

        order = list(range(len(chosen)))
        rng.shuffle(order)
        chunks = [
            order[start : start + batch_size]
            for start in range(0, len(order), batch_size)
        ]
        start = time.perf_counter()
        for chunk in chunks:
            _ = chosen.fetch(chunk)
        epoch_with_ms = (time.perf_counter() - start) * 1000.0
        start = time.perf_counter()
        for chunk in chunks:
            ids = [chosen.ids[position] for position in chunk]
            _ = direct.fetch(ids)
        epoch_without_ms = (time.perf_counter() - start) * 1000.0

        print(f"Dataset: {dataset}")
        print(f"Images: {selection.table.num_rows} total, {len(filtered)} after filter")
        print(f"Filter: width >= {min_width}, height >= {min_height}")
        print(f"Batch size: {batch_size}; repeats: {options.repeats}")
        print()
        print("| Measurement | With index | Without index | Speedup |")
        print("| --- | ---: | ---: | ---: |")
        comparisons = [
            ("Filter metadata", filter_ms, direct_filter_ms),
            ("Read one random image", single_with_ms, single_without_ms),
            (f"Read batch of {batch_size}", batch_with_ms, batch_without_ms),
            (f"Read epoch of {len(chosen)} images", epoch_with_ms, epoch_without_ms),
        ]
        rows = [
            ("Build index (one-time, no cache)", format_ms(build_ms), "-", "-"),
            (
                "Index cache hit (vs first build)",
                format_ms(cache_ms),
                format_ms(build_ms),
                speedup(cache_ms, build_ms),
            ),
            *(
                (
                    label,
                    format_ms(with_ms),
                    format_ms(without_ms),
                    speedup(with_ms, without_ms),
                )
                for label, with_ms, without_ms in comparisons
            ),
        ]
        for row in rows:
            print(f"| {row[0]} | {row[1]} | {row[2]} | {row[3]} |")
        out = Path(options.out)
        save_chart(comparisons, out, build_ms)
        print()
        print(
            "Read timings exclude index build and image decoding; places are cached first. "
            "Index cache hit times a repeated index() call for the same path and options "
            "against the first build."
        )
        print(f"Chart saved to {out.resolve()}")
    finally:
        direct.close()


def save_chart(
    comparisons: Sequence[tuple[str, float, float]], out: Path, build_ms: float
) -> None:
    """Save a horizontal bar chart of the with-index and without-index timings to out."""
    labels = [label for label, _, _ in comparisons]
    with_ms = [with_time for _, with_time, _ in comparisons]
    without_ms = [without_time for _, _, without_time in comparisons]
    positions = list(range(len(labels)))
    height = 0.36
    fig, ax = plt.subplots(figsize=(9, 4.8), layout="constrained")
    bars_with = ax.barh(
        [position - height / 2 for position in positions],
        with_ms,
        height,
        label="With index",
        color="#4C78A8",
    )
    bars_without = ax.barh(
        [position + height / 2 for position in positions],
        without_ms,
        height,
        label="Without index",
        color="#F58518",
    )
    ax.set_xscale("log")
    ax.set_yticks(positions, labels)
    ax.invert_yaxis()
    ax.set_xlabel("Time per operation (ms, log scale)")
    ax.set_title(
        f"duckroom in-memory index vs direct DuckDB (one-time index build {format_ms(build_ms)})"
    )
    for bars, values in ((bars_with, with_ms), (bars_without, without_ms)):
        ax.bar_label(bars, labels=[format_ms(value) for value in values], padding=3)
    ax.set_xlim(right=max(*with_ms, *without_ms) * 6)
    ax.grid(axis="x", which="both", alpha=0.25)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, loc="upper right")
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=200)
    plt.close(fig)


def main() -> None:
    """Run the benchmark on the given dataset, a local dataset, or synthetic data."""
    options = parse_args()
    if options.dataset is not None:
        dataset = Path(options.dataset).expanduser()
        if not dataset_exists(dataset):
            raise SystemExit(f"No parquet file found at {dataset}")
        run_benchmark(dataset, options)
        return
    for candidate in DEFAULT_DATA:
        if dataset_exists(candidate):
            run_benchmark(candidate, options)
            return
    with tempfile.TemporaryDirectory() as temporary:
        dataset = make_synthetic(Path(temporary), options.rows)
        print(
            f"No local dataset found in python/data; generated {options.rows} synthetic images."
        )
        run_benchmark(dataset, options)


if __name__ == "__main__":
    main()
