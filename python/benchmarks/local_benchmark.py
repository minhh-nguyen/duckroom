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
import glob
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
# 0 means optimize() chooses, from the size of a row: this is what users get.
row_group_size = 0

# Rows of each file of the original layout, in file order. A row's id in that layout is its
# row number counted over all files, the same number optimize() gives it.
original_rows: dict[str, int] = {}

# Filled from the data in main(), so that every dataset gets the same kind of workload.
size_threshold = 0  # median image size in bytes: "size >= it" keeps half of the images
width_threshold: int | None = None  # median width; None if every image has one width
class_value: object = 0  # the most common label, for the class-subset workload
sample_ids: list[int] = []  # the images "fetch 100 ids" asks for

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


def extension_version() -> str:
    """Version of the duckroom extension that connect() loads."""
    rows = (
        connect()
        .execute(
            "SELECT extension_version FROM duckdb_extensions() WHERE extension_name = 'duckroom'"
        )
        .fetchall()
    )
    return str(rows[0][0]) if rows else "unknown"


def open_connection(threads: int) -> duckdb.DuckDBPyConnection:
    con = connect()
    _ = con.execute(f"SET threads = {threads}")
    return con


def table(files: list[str], extra: str = "") -> str:
    """The FROM item that reads all these files as one table."""
    return f"read_parquet({files!r}{extra})"


def file_starts(files: list[str]) -> dict[str, int]:
    """The id of the first row of each file of the original layout."""
    counts = list(original_rows.values())
    return {file: sum(counts[:n]) for n, file in enumerate(files)}


def fetch(
    con: duckdb.DuckDBPyConnection, layout: str, files: list[str], ids: list[int]
) -> list[Row]:
    """Read the images with these row numbers, the way each layout allows it."""
    if layout != "original":
        wanted = ", ".join(map(str, ids))
        return con.execute(
            f"SELECT id, {image_column}, {label_column} FROM {table(files)} WHERE id IN ({wanted})"
        ).fetchall()
    # The original has no id: a row is its file and its row number inside that file.
    # Asking per file lets DuckDB skip the other files.
    starts = file_starts(files)
    stops = [
        start + count for start, count in zip(starts.values(), original_rows.values())
    ]
    parts: list[str] = []
    for (file, start), stop in zip(starts.items(), stops, strict=True):
        inside = [i - start for i in ids if start <= i < stop]
        if inside:
            parts.append(
                f"(filename = '{file}' AND file_row_number IN ({', '.join(map(str, inside))}))"
            )
    rows = con.execute(
        f"SELECT file_row_number, filename, {image_column}, {label_column} "
        + f"FROM {table(files, ', file_row_number = true, filename = true')} "
        + f"WHERE {' OR '.join(parts)}"
    ).fetchall()
    return [(row[0] + starts[row[1]], row[2], row[3]) for row in rows]


def size_condition(layout: str) -> str:
    column = f"octet_length({image_column})" if layout == "original" else "size"
    return f"{column} >= {size_threshold}"


def width_condition(layout: str) -> str:
    column = (
        f"image_metadata({image_column}).width" if layout == "original" else "width"
    )
    return f"{column} >= {width_threshold}"


def label_condition() -> str:
    return f"{label_column} = {class_value!r}"


def filter_sql(layout: str, files: list[str], condition: str) -> str:
    return f"SELECT count(*) FROM {table(files)} WHERE {condition}"


def label_sql(files: list[str]) -> str:
    return f"SELECT {label_column}, count(*) FROM {table(files)} GROUP BY {label_column} ORDER BY {label_column}"


def duplicates_sql(layout: str, files: list[str]) -> str:
    """How many images appear more than once: the original has to hash every image."""
    digest = f"md5({image_column})" if layout == "original" else "md5"
    return (
        f"SELECT count(*) FROM (SELECT {digest} AS h FROM {table(files)} "
        + "GROUP BY h HAVING count(*) > 1)"
    )


def stats_sql(layout: str, files: list[str]) -> str:
    """Images per format and size: the original has to read every header."""
    if layout == "original":
        return (
            "SELECT meta.format, meta.width, meta.height, count(*) FROM "
            + f"(SELECT image_metadata({image_column}) AS meta FROM {table(files)}) "
            + "GROUP BY ALL ORDER BY ALL"
        )
    return f"SELECT format, width, height, count(*) FROM {table(files)} GROUP BY ALL ORDER BY ALL"


def pick_class_subset(ids: list[int]) -> list[int]:
    return random.Random(SEED + 2).sample(ids, min(32, len(ids)))


def choose_workloads(sources: list[str], rows: int) -> None:
    """Set the thresholds from the data, so every dataset gets the same kind of workload."""
    global size_threshold, width_threshold, class_value, sample_ids
    con = open_connection(os.cpu_count() or 1)
    original = table(sources)
    width = f"image_metadata({image_column}).width"
    size, median_width, distinct_widths = con.execute(
        f"SELECT quantile_disc(octet_length({image_column}), 0.5), "
        + f"quantile_disc({width}, 0.5), count(DISTINCT {width}) FROM {original}"
    ).fetchall()[0]
    size_threshold = int(size)
    width_threshold = int(median_width) if distinct_widths > 1 else None
    class_value = con.execute(
        f"SELECT {label_column} FROM {original} GROUP BY {label_column} "
        + f"ORDER BY count(*) DESC, {label_column} LIMIT 1"
    ).fetchall()[0][0]
    sample_ids = sorted(random.Random(SEED + 4).sample(range(rows), min(100, rows)))
    con.close()


def check_same_results(files: dict[str, list[str]]) -> Raw:
    """Stop if the layouts answer a workload differently; keep how many rows each matches."""
    answers: dict[str, dict[str, object]] = defaultdict(dict)
    for layout in LAYOUTS:
        con = open_connection(os.cpu_count() or 1)
        paths = files[layout]
        answers["filter_by_size"][layout] = con.execute(
            filter_sql(layout, paths, size_condition(layout))
        ).fetchall()
        if width_threshold is not None:
            answers["filter_by_width"][layout] = con.execute(
                filter_sql(layout, paths, width_condition(layout))
            ).fetchall()
        answers["class_subset_32"][layout] = [
            [i] for i in ids_where(con, layout, paths, label_condition())
        ]
        answers["find_duplicates"][layout] = con.execute(
            duplicates_sql(layout, paths)
        ).fetchall()
        answers["dataset_stats"][layout] = con.execute(
            stats_sql(layout, paths)
        ).fetchall()
        answers["fetch_100_ids"][layout] = sorted(fetch(con, layout, paths, sample_ids))
        con.close()
    raw: Raw = []
    for name, by_layout in answers.items():
        first = by_layout[LAYOUTS[0]]
        assert all(v == first for v in by_layout.values()), f"{name}: layouts differ"
        # How many rows (or groups) the workload returns, the same for every layout.
        rows = cast("list[tuple[int, ...]]", first)
        counts = name.startswith("filter") or name == "find_duplicates"
        matched = rows[0][0] if counts else len(rows)
        for layout in LAYOUTS:
            raw.append((name, 0, layout, "result", "rows", 0, float(matched)))
    return raw


def ids_where(
    con: duckdb.DuckDBPyConnection, layout: str, files: list[str], condition: str
) -> list[int]:
    """The ids of the images that satisfy the condition, found without reading the images."""
    if layout != "original":
        rows = con.execute(
            f"SELECT id FROM {table(files)} WHERE {condition} ORDER BY id"
        ).fetchall()
        return [row[0] for row in rows]
    starts = file_starts(files)
    rows = con.execute(
        "SELECT file_row_number, filename "
        + f"FROM {table(files, ', file_row_number = true, filename = true')} WHERE {condition}"
    ).fetchall()
    return sorted(row[0] + starts[row[1]] for row in rows)


def decode(blob: bytes) -> np.ndarray:
    image = Image.open(io.BytesIO(blob)).convert("RGB").resize((SIZE, SIZE))
    return np.asarray(image).transpose(2, 0, 1).astype("float32") / 255


def timed(action: Callable[[], object]) -> float:
    _ = gc.collect()
    start = time.perf_counter()
    _ = action()
    return (time.perf_counter() - start) * 1000


WORKLOADS: tuple[str, ...] = (
    "filter_by_size",
    "filter_by_width",
    "class_subset_32",
    "fetch_100_ids",
    "find_duplicates",
    "dataset_stats",
    "fetch_1_image",
    "count_by_label",
    "sequential_read_all_images",
    "random_epoch_read",
    "filter_then_epoch",
    "random_epoch_read_decode_resize",
)


def actions(
    con: duckdb.DuckDBPyConnection,
    layout: str,
    files: list[str],
    batches: list[list[int]],
    flat: list[int],
) -> dict[str, tuple[int, Callable[[], object]]]:
    """Each workload as (how many operations it times, what to run)."""

    def epoch(decoding: bool) -> None:
        for batch in batches:
            rows = fetch(con, layout, files, batch)
            assert len(rows) == len(batch)
            if decoding:
                for _, blob, _ in rows:
                    _ = decode(blob)

    def class_subset() -> None:
        ids = ids_where(con, layout, files, label_condition())
        _ = fetch(con, layout, files, pick_class_subset(ids))

    def filter_then_epoch() -> None:
        ids = ids_where(con, layout, files, size_condition(layout))
        random.Random(SEED + 3).shuffle(ids)
        for i in range(0, len(ids), BATCH):
            _ = fetch(con, layout, files, ids[i : i + BATCH])

    found: dict[str, tuple[int, Callable[[], object]]] = {
        "filter_by_size": (
            1,
            lambda: con.execute(
                filter_sql(layout, files, size_condition(layout))
            ).fetchall(),
        ),
        "class_subset_32": (1, class_subset),
        "fetch_100_ids": (1, lambda: fetch(con, layout, files, sample_ids)),
        "find_duplicates": (
            1,
            lambda: con.execute(duplicates_sql(layout, files)).fetchall(),
        ),
        "dataset_stats": (1, lambda: con.execute(stats_sql(layout, files)).fetchall()),
        "fetch_1_image": (
            50,
            lambda: [fetch(con, layout, files, [i]) for i in flat[:50]],
        ),
        "count_by_label": (1, lambda: con.execute(label_sql(files)).fetchall()),
        "sequential_read_all_images": (
            1,
            lambda: con.execute(
                f"SELECT {image_column}, {label_column} FROM {table(files)}"
            ).fetchall(),
        ),
        "random_epoch_read": (1, lambda: epoch(False)),
        "filter_then_epoch": (1, filter_then_epoch),
        "random_epoch_read_decode_resize": (1, lambda: epoch(True)),
    }
    if width_threshold is not None:
        found["filter_by_width"] = (
            1,
            lambda: con.execute(
                filter_sql(layout, files, width_condition(layout))
            ).fetchall(),
        )
    return found


def measure_time(
    files: dict[str, list[str]],
    batches: list[list[int]],
    thread_counts: list[int],
    reps: int,
) -> Raw:
    raw: Raw = []
    order = random.Random(SEED + 1)
    flat = [i for batch in batches for i in batch]
    names = [name for name in WORKLOADS if name != "filter_by_width" or width_threshold]

    for threads in thread_counts:
        for rep in range(-1, reps):  # rep -1 only fills the OS page cache
            cells = [(layout, name) for layout in LAYOUTS for name in names]
            order.shuffle(cells)
            for layout, name in cells:
                # A new connection: nothing DuckDB cached for another cell helps this one.
                con = open_connection(threads)
                scale, action = actions(con, layout, files[layout], batches, flat)[name]
                value = timed(action) / scale
                con.close()
                if rep >= 0:
                    raw.append((name, threads, layout, "time", "ms", rep, value))
            print(f"threads={threads} repeat {rep + 1}/{reps}", flush=True)
    return raw


def measure_http(
    files: dict[str, list[str]], batches: list[list[int]], threads: int
) -> Raw:
    Counter.files = {
        f"{name}-{n}.parquet": Path(file).read_bytes()
        for name, paths in files.items()
        for n, file in enumerate(paths)
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), Counter)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    raw: Raw = []
    flat = [i for batch in batches for i in batch]
    for layout in LAYOUTS:
        url = [
            f"http://127.0.0.1:{server.server_port}/{layout}-{n}.parquet"
            for n in range(len(files[layout]))
        ]
        con: duckdb.DuckDBPyConnection

        def all_batches() -> None:
            for batch in batches:
                assert len(fetch(con, layout, url, batch)) == len(batch)

        tasks: list[tuple[str, int, Callable[[], object]]] = [
            (
                "filter_by_size",
                0,
                lambda: con.execute(
                    filter_sql(layout, url, size_condition(layout))
                ).fetchall(),
            ),
            (
                "class_subset_32",
                0,
                lambda: fetch(
                    con,
                    layout,
                    url,
                    pick_class_subset(ids_where(con, layout, url, label_condition())),
                ),
            ),
            ("fetch_100_ids", 0, lambda: fetch(con, layout, url, sample_ids)),
            (
                "find_duplicates",
                0,
                lambda: con.execute(duplicates_sql(layout, url)).fetchall(),
            ),
            (
                "dataset_stats",
                0,
                lambda: con.execute(stats_sql(layout, url)).fetchall(),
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


def count_rows(files: list[str]) -> int:
    return sum(footer(file).num_rows for file in files)


def check_same_rows(files: dict[str, list[str]]) -> None:
    """Stop if a layout returns other images or labels: its numbers would mean nothing."""
    found: list[list[Row]] = []
    for layout in LAYOUTS:
        con = open_connection(1)
        rows = count_rows(files[layout])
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
    global image_column, label_column, row_group_size
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument(
        "file",
        help="original parquet file, or a quoted glob for a dataset in several shards",
    )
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
        "--row-group-size",
        type=int,
        default=row_group_size,
        help="rows per row group written by optimize(); 0 (default) lets it choose",
    )
    args = parser.parse_args()
    image_column = cast(str, args.image)
    label_column = cast(str, args.label)
    # 0 means "let optimize() choose"; None is how that is spelled.
    rows_per_group = cast(int, args.row_group_size) or None
    pattern = os.path.expanduser(cast(str, args.file))
    sources = sorted(glob.glob(pattern))
    assert sources, f"no file matches {pattern}"
    original_rows.clear()
    original_rows.update({file: footer(file).num_rows for file in sources})
    choose_workloads(sources, sum(original_rows.values()))
    out = cast(Path, args.out)
    reps = cast(int, args.reps)
    cores = os.cpu_count() or 1

    raw: Raw = []
    with tempfile.TemporaryDirectory() as temporary:
        for rep in range(-1, reps):
            target = Path(temporary) / f"run{rep}"
            elapsed = timed(
                lambda target=target: optimize(
                    pattern, out=target, row_group_size=rows_per_group
                )
            )
            if rep >= 0:
                raw.append(
                    ("run_optimize", cores, "optimized", "time", "ms", rep, elapsed)
                )
            shutil.rmtree(target)
        optimized = [
            str(file)
            for file in optimize(
                pattern,
                out=Path(temporary) / "optimized",
                row_group_size=rows_per_group,
            ).files
        ]
        no_index: list[str] = []
        for number, file in enumerate(optimized):
            no_index.append(str(Path(temporary) / f"no_index-{number}.parquet"))
            table_in_memory = pq.read_table(
                file
            )  # pyright: ignore[reportUnknownMemberType]
            # Same writer settings as optimize(), except for the index.
            pq.write_table(  # pyright: ignore[reportUnknownMemberType]
                table_in_memory,
                no_index[-1],
                compression="none",
                use_dictionary=False,
                row_group_size=footer(file).row_group(0).num_rows,
                write_page_index=False,
                # Without this, every image is stored three times (value, min, max), which
                # inflates this layout only, and hides what the page index alone brings.
                write_statistics=statistics_columns(table_in_memory.schema),
                data_page_size=1,
                write_batch_size=1,
            )
            del table_in_memory
        files = dict(zip(LAYOUTS, (sources, no_index, optimized), strict=True))
        check_same_rows(files)
        raw += check_same_results(files)

        for layout, paths in files.items():
            mds = [footer(file) for file in paths]
            for name, unit, value in (
                ("file_size", "MB", sum(os.path.getsize(f) for f in paths) / 1e6),
                ("footer_size", "KB", sum(md.serialized_size for md in mds) / 1e3),
                ("row_groups", "count", sum(md.num_row_groups for md in mds)),
                ("columns", "count", mds[0].num_columns),
            ):
                raw.append((name, 0, layout, "layout", unit, 0, value))

        rows = count_rows(sources)
        ids = list(range(rows))
        random.Random(SEED).shuffle(ids)
        batches = [ids[i : i + BATCH] for i in range(0, rows, BATCH)]

        raw += measure_http(files, batches, cores)
        raw += measure_time(files, batches, [cores, 1], reps)

        # The simplest alternative when the dataset fits in memory: read it once, keep it.
        for rep in range(reps):
            con = open_connection(cores)
            kept: list[tuple[bytes, int]] = []
            sql = f"SELECT {image_column}, {label_column} FROM {table(sources)}"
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
            ["file", ", ".join(Path(file).name for file in sources)],
            ["rows", rows],
            ["cpu", cpu],
            ["cores", cores],
            ["ram_gib", os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") >> 30],
            ["os", platform.platform()],
            ["python", platform.python_version()],
            ["duckdb", duckdb.__version__],
            ["duckroom_extension", os.environ.get("DUCKROOM_EXTENSION") or "installed"],
            ["extension_version", extension_version()],
            ["pyarrow", pa.__version__],
            ["pillow", PIL.__version__],
            ["batch_size", BATCH],
            ["batches_per_epoch", len(batches)],
            ["size_threshold_bytes", size_threshold],
            [
                "width_threshold",
                width_threshold if width_threshold is not None else "none",
            ],
            ["class_subset_label", class_value],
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
