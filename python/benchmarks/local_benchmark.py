"""Compare a parquet image file with the one optimize() writes, on this machine.

Three layouts of the same images: the original, the output of optimize(), and that output without
its page index, which shows what the index alone brings. Times are local reads with the file in the
OS page cache. Bytes and requests are counted by an HTTP server on this machine, so they show how
much DuckDB asks for over HTTP; they say nothing about network time.

Writes comparison.csv (median, min, max), raw.csv (every repeat) and environment.csv to --out.
From the python folder, with DUCKROOM_EXTENSION set as for the tests:

    PYTHONPATH=. uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow \\
      --with numpy python benchmarks/local_benchmark.py train.parquet --out benchmarks/results
"""

import argparse
import csv
import gc
import io
import os
import platform
import random
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast, override

import duckdb
import numpy as np
import PIL
import pyarrow as pa
import pyarrow.parquet as pq
from PIL import Image

from duckroom import optimize
from duckroom.connection import connect
from duckroom.optimize import statistics_columns

LAYOUTS: tuple[str, ...] = ("original", "optimized_no_page_index", "optimized")
BATCH = 32
SIZE = 224
SEED = 0

# Set from the command line: datasets do not name their columns the same everywhere.
image_column = "image.bytes"
label_column = "labels"
min_width = 200
# 0 means optimize() chooses, from the size of a row: this is what users get.
row_group_size = 0

Row = tuple[int, bytes, int]
Raw = list[tuple[str, int, str, str, str, int, float]]


class Counter(BaseHTTPRequestHandler):
    """Serve byte ranges of the files, and count what is sent."""

    protocol_version: str = "HTTP/1.1"
    files: dict[str, bytes] = {}
    lock: threading.Lock = threading.Lock()
    gets: int = 0
    sent: int = 0

    def respond(self, body: bool) -> None:
        data = self.files[self.path.strip("/")]
        match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        start, end = 0, len(data)
        if match:
            start = int(match[1])
            end = min(int(match[2]) + 1, end) if match[2] else end
        if body:
            # Before the body: the client can finish and read the counters first.
            with Counter.lock:
                Counter.gets += 1
                Counter.sent += end - start
        self.send_response(206 if match else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start))
        if match:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(data)}")
        self.end_headers()
        if body:
            _ = self.wfile.write(memoryview(data)[start:end])

    def do_GET(self) -> None:
        self.respond(True)

    def do_HEAD(self) -> None:
        self.respond(False)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def open_connection(threads: int) -> duckdb.DuckDBPyConnection:
    con = connect()
    _ = con.execute(f"SET threads = {threads}")
    return con


def fetch(
    con: duckdb.DuckDBPyConnection, layout: str, file: str, ids: list[int]
) -> list[Row]:
    """Read the images with these row numbers, the way each layout allows it."""
    wanted = ", ".join(map(str, ids))
    if layout == "original":
        sql = (
            f"SELECT file_row_number, {image_column}, {label_column} "
            + f"FROM read_parquet('{file}', file_row_number = true) "
            + f"WHERE file_row_number IN ({wanted})"
        )
    else:
        sql = f"SELECT id, {image_column}, {label_column} FROM '{file}' WHERE id IN ({wanted})"
    return con.execute(sql).fetchall()


def filter_sql(layout: str, file: str) -> str:
    width = f"image_metadata({image_column}).width" if layout == "original" else "width"
    return f"SELECT count(*) FROM '{file}' WHERE {width} >= {min_width}"


def label_sql(file: str) -> str:
    return f"SELECT {label_column}, count(*) FROM '{file}' GROUP BY {label_column} ORDER BY {label_column}"


def decode(blob: bytes) -> np.ndarray:
    image = Image.open(io.BytesIO(blob)).convert("RGB").resize((SIZE, SIZE))
    return np.asarray(image).transpose(2, 0, 1).astype("float32") / 255


def timed(action: Callable[[], object]) -> float:
    _ = gc.collect()
    start = time.perf_counter()
    _ = action()
    return (time.perf_counter() - start) * 1000


def measure_time(
    files: dict[str, str], batches: list[list[int]], thread_counts: list[int], reps: int
) -> Raw:
    raw: Raw = []
    order = random.Random(SEED + 1)
    flat = [i for batch in batches for i in batch]

    def epoch(con: duckdb.DuckDBPyConnection, layout: str, decoding: bool) -> None:
        for batch in batches:
            rows = fetch(con, layout, files[layout], batch)
            assert len(rows) == len(batch)
            if decoding:
                for _, blob, _ in rows:
                    _ = decode(blob)

    for threads in thread_counts:
        for rep in range(-1, reps):  # rep -1 only fills the OS page cache
            cells = [(layout, n) for layout in LAYOUTS for n in range(6)]
            order.shuffle(cells)
            for layout, number in cells:
                file = files[layout]
                # A new connection: nothing DuckDB cached for another cell helps this one.
                con = open_connection(threads)
                name, unit, scale, action = (
                    (
                        "filter_by_width",
                        "ms",
                        1,
                        lambda: con.execute(filter_sql(layout, file)).fetchall(),
                    ),
                    (
                        "count_by_label",
                        "ms",
                        1,
                        lambda: con.execute(label_sql(file)).fetchall(),
                    ),
                    (
                        "fetch_1_image",
                        "ms",
                        50,
                        lambda: [fetch(con, layout, file, [i]) for i in flat[:50]],
                    ),
                    (
                        "sequential_read_all_images",
                        "ms",
                        1,
                        lambda: con.execute(
                            f"SELECT {image_column}, {label_column} FROM '{file}'"
                        ).fetchall(),
                    ),
                    (
                        "random_epoch_read",
                        "ms",
                        1,
                        lambda: epoch(con, layout, False),
                    ),
                    (
                        "random_epoch_read_decode_resize",
                        "ms",
                        1,
                        lambda: epoch(con, layout, True),
                    ),
                )[number]
                value = timed(action) / scale
                con.close()
                if rep >= 0:
                    raw.append((name, threads, layout, "time", unit, rep, value))
            print(f"threads={threads} repeat {rep + 1}/{reps}", flush=True)
    return raw


def measure_http(files: dict[str, str], batches: list[list[int]], threads: int) -> Raw:
    Counter.files = {
        f"{name}.parquet": Path(file).read_bytes() for name, file in files.items()
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), Counter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    raw: Raw = []
    flat = [i for batch in batches for i in batch]
    for layout in LAYOUTS:
        url = f"http://127.0.0.1:{server.server_port}/{layout}.parquet"
        con: duckdb.DuckDBPyConnection

        def all_batches() -> None:
            for batch in batches:
                assert len(fetch(con, layout, url, batch)) == len(batch)

        tasks: list[tuple[str, int, Callable[[], object]]] = [
            (
                "filter_by_width",
                0,
                lambda: con.execute(filter_sql(layout, url)).fetchall(),
            ),
            ("count_by_label", 0, lambda: con.execute(label_sql(url)).fetchall()),
            *(
                ("fetch_1_image", n, lambda i=i: fetch(con, layout, url, [i]))
                for n, i in enumerate(flat[:20])
            ),
            *(
                ("fetch_batch_of_32", n, lambda b=b: fetch(con, layout, url, b))
                for n, b in enumerate(batches[:20])
            ),
            # One connection for the whole epoch: DuckDB may reuse what it already read.
            ("random_epoch_read", 0, all_batches),
        ]
        for name, rep, action in tasks:
            con = open_connection(threads)
            Counter.gets = Counter.sent = 0
            _ = action()
            con.close()
            raw.append(
                (name, threads, layout, "http_bytes", "MB", rep, Counter.sent / 1e6)
            )
            raw.append(
                (name, threads, layout, "http_requests", "GET", rep, Counter.gets)
            )
    server.shutdown()
    return raw


def footer(file: str | Path) -> pq.FileMetaData:
    return pq.read_metadata(file)  # pyright: ignore[reportUnknownMemberType]


def check_same_rows(files: dict[str, str]) -> None:
    """Stop if a layout returns other images or labels: its numbers would mean nothing."""
    found: list[list[Row]] = []
    for layout in LAYOUTS:
        con = open_connection(1)
        rows = footer(files[layout]).num_rows
        found.append(sorted(fetch(con, layout, files[layout], list(range(rows)))))
        con.close()
    assert found[0] == found[1] == found[2], "the layouts hold different rows"


def write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    print("wrote", path)


def summarize(raw: Raw) -> list[list[object]]:
    groups: dict[tuple[str, int, str, str], dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for name, threads, layout, metric, unit, _, value in raw:
        groups[name, threads, metric, unit][layout].append(value)
    rows: list[list[object]] = []
    for (name, threads, metric, unit), values in groups.items():
        row: list[object] = [name, threads or "", metric, unit]
        row.append(max(len(v) for v in values.values()))
        for layout in LAYOUTS:
            v = values.get(layout)
            row += (
                [f"{f(v):.4g}" if f(v) < 1000 else f"{f(v):.1f}" for f in STATS]
                if v
                else ["", "", ""]
            )
        if "original" in values and "optimized" in values:
            before, after = (
                statistics.median(values[k]) for k in ("original", "optimized")
            )
            row.append(f"{before / after:.2f}" if after else "")
        else:
            row.append("")
        rows.append(row)
    return rows


STATS: tuple[Callable[[list[float]], float], ...] = (statistics.median, min, max)


def main() -> None:
    global image_column, label_column, min_width, row_group_size
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument("file", type=Path, help="original parquet file")
    _ = parser.add_argument("--out", type=Path, required=True, help="folder for CSVs")
    _ = parser.add_argument("--reps", type=int, default=10)
    _ = parser.add_argument(
        "--image",
        default=image_column,
        help="image column, e.g. img.bytes (default: image.bytes)",
    )
    _ = parser.add_argument(
        "--label", default=label_column, help="label column (default: labels)"
    )
    _ = parser.add_argument(
        "--filter-width",
        type=int,
        default=min_width,
        help="minimum width for the filter workload (default: 200)",
    )
    _ = parser.add_argument(
        "--row-group-size",
        type=int,
        default=row_group_size,
        help="rows per row group written by optimize(); 0 (default) lets it choose",
    )
    args = parser.parse_args()
    image_column = cast(str, args.image)
    label_column = cast(str, args.label)
    min_width = cast(int, args.filter_width)
    # 0 means "let optimize() choose"; None is how that is spelled.
    rows_per_group = cast(int, args.row_group_size) or None
    source = cast(Path, args.file).expanduser()
    out = cast(Path, args.out)
    reps = cast(int, args.reps)
    cores = os.cpu_count() or 1

    raw: Raw = []
    with tempfile.TemporaryDirectory() as temporary:
        for rep in range(-1, reps):
            target = Path(temporary) / f"run{rep}"
            elapsed = timed(
                lambda target=target: optimize(
                    source, out=target, row_group_size=rows_per_group
                )
            )
            if rep >= 0:
                raw.append(
                    ("run_optimize", cores, "optimized", "time", "ms", rep, elapsed)
                )
            shutil.rmtree(target)
        optimized = optimize(
            source, out=Path(temporary) / "optimized", row_group_size=rows_per_group
        ).files[0]
        no_index = Path(temporary) / "no_index.parquet"
        table = pq.read_table(optimized)  # pyright: ignore[reportUnknownMemberType]
        group = footer(optimized).row_group(0).num_rows
        # Same writer settings as optimize(), except for the index.
        pq.write_table(  # pyright: ignore[reportUnknownMemberType]
            table,
            no_index,
            compression="none",
            use_dictionary=False,
            row_group_size=group,
            write_page_index=False,
            # Without this, every image is stored three times (value, min, max), which
            # inflates this layout only, and hides what the page index alone brings.
            write_statistics=statistics_columns(table.schema),
            data_page_size=1,
            write_batch_size=1,
        )
        del table
        files = dict(zip(LAYOUTS, map(str, (source, no_index, optimized)), strict=True))
        check_same_rows(files)

        for layout, file in files.items():
            md = footer(file)
            for name, unit, value in (
                ("file_size", "MB", os.path.getsize(file) / 1e6),
                ("footer_size", "KB", md.serialized_size / 1e3),
                ("row_groups", "count", md.num_row_groups),
                ("columns", "count", md.num_columns),
            ):
                raw.append((name, 0, layout, "layout", unit, 0, value))

        rows = footer(source).num_rows
        ids = list(range(rows))
        random.Random(SEED).shuffle(ids)
        batches = [ids[i : i + BATCH] for i in range(0, rows, BATCH)]

        raw += measure_http(files, batches, cores)
        raw += measure_time(files, batches, [cores, 1], reps)

        # The simplest alternative when the dataset fits in memory: read it once, keep it.
        for rep in range(reps):
            con = open_connection(cores)
            kept: list[tuple[bytes, int]] = []
            sql = f"SELECT {image_column}, {label_column} FROM '{source}'"
            elapsed = timed(lambda: kept.extend(con.execute(sql).fetchall()))
            raw.append(
                ("load_all_to_ram_once", cores, "original", "time", "ms", rep, elapsed)
            )
            elapsed = timed(lambda: [[kept[i] for i in b] for b in batches])
            raw.append(
                (
                    "random_epoch_from_ram",
                    cores,
                    "original",
                    "time",
                    "ms",
                    rep,
                    elapsed,
                )
            )
            con.close()

    out.mkdir(parents=True, exist_ok=True)
    write_csv(
        out / "raw.csv",
        ["workload", "threads", "layout", "metric", "unit", "repeat", "value"],
        [list(row) for row in raw],
    )
    header = ["workload", "threads", "metric", "unit", "repeats"]
    header += [f"{layout}_{s}" for layout in LAYOUTS for s in ("median", "min", "max")]
    write_csv(
        out / "comparison.csv",
        [*header, "original_over_optimized"],
        summarize(raw),
    )
    cpu = platform.processor()
    if platform.system() == "Darwin":
        cpu = subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
        ).strip()
    write_csv(
        out / "environment.csv",
        ["setting", "value"],
        [
            ["date", time.strftime("%Y-%m-%d")],
            ["file", source.name],
            ["rows", rows],
            ["cpu", cpu],
            ["cores", cores],
            ["ram_gib", os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 30],
            ["os", platform.platform()],
            ["python", platform.python_version()],
            ["duckdb", duckdb.__version__],
            ["pyarrow", pa.__version__],
            ["pillow", PIL.__version__],
            ["batch_size", BATCH],
            ["batches_per_epoch", len(batches)],
            ["filter_width", min_width],
            ["decode_size", f"{SIZE}x{SIZE}"],
            ["decode_processes", 1],
            ["row_group_size", rows_per_group or "auto"],
            ["repeats", reps],
            ["seed", SEED],
            ["os_page_cache", "warm"],
        ],
    )


if __name__ == "__main__":
    main()
