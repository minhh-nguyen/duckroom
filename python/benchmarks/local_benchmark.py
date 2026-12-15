"""Compare the layouts of a parquet image dataset on this machine.

Layouts: original, optimize() output (with and without its page index), and the index file
duckroom.index() writes. The index layout reads images through DuckDB for now. Times are local
reads with files in the OS page cache. An HTTP server on this machine counts what DuckDB asks for.

Writes comparison.csv, raw.csv and environment.csv to --out. From the python folder:

    PYTHONPATH=. uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow \\
      --with numpy python benchmarks/local_benchmark.py train.parquet --out results
"""

# pyright: reportUnusedCallResult=false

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
from bisect import bisect_right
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

from duckroom import index as write_index
from duckroom import optimize
from duckroom.connection import connect
from duckroom.optimize import statistics_columns
from duckroom.selection import Selection
from duckroom.selection import open as open_selection

ALL_LAYOUTS = ("original", "optimized_no_page_index", "optimized", "index")
WORKLOADS = tuple(
    (
        "filter_by_size filter_by_width class_subset_32 fetch_100_ids find_duplicates "
        + "dataset_stats fetch_1_image count_by_label sequential_read_all_images "
        + "random_epoch_read filter_then_epoch random_epoch_read_decode_resize"
    ).split()
)
HTTP_QUERIES = ("filter_by_size", "find_duplicates", "dataset_stats", "count_by_label")
BATCH, SIZE, SEED = 32, 224, 0
SCALES = {"fetch_1_image": 50}
STATS: tuple[Callable[[list[float]], float], ...] = (statistics.median, min, max)
Con = duckdb.DuckDBPyConnection
Row = tuple[int, bytes, object]  # id, image bytes, label
# workload, threads, layout, metric, unit, repeat, value
Raw = list[tuple[str, int, str, str, str, int, float]]
Run = Callable[[Con], object]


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
            self.wfile.write(memoryview(data)[start:end])

    def do_GET(self) -> None:
        self.respond(True)

    def do_HEAD(self) -> None:
        self.respond(False)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def open_connection(threads: int) -> Con:
    con = connect()
    con.execute(f"SET threads = {threads}")
    return con


def table(files: list[str], extra: str = "") -> str:
    return f"read_parquet({files!r}{extra})"


def footer(file: str | Path) -> pq.FileMetaData:
    return pq.read_metadata(file)  # pyright: ignore[reportUnknownMemberType]


def total_bytes(files: list[str]) -> int:
    return sum(os.path.getsize(file) for file in files)


def memory_limit() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2


def split_list(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


def timed(action: Callable[[], object]) -> float:
    gc.collect()
    start = time.perf_counter()
    action()
    return (time.perf_counter() - start) * 1000


def put(o: Raw, n: str, t: int, l: str, p: int, v: float) -> None:
    o.append((n, t, l, "time", "ms", p, v))


def put_m(
    o: Raw, n: str, t: int, l: str, p: int, v: float, m: str = "result", u: str = "rows"
) -> None:
    o.append((n, t, l, m, u, p, v))


def decode(blob: bytes) -> np.ndarray:
    image = Image.open(io.BytesIO(blob)).convert("RGB").resize((SIZE, SIZE))
    return np.asarray(image).transpose(2, 0, 1).astype("float32") / 255


def extension_version() -> str:
    con = connect()
    try:
        rows = con.execute(
            "SELECT extension_version FROM duckdb_extensions() "
            + "WHERE extension_name = 'duckroom'"
        ).fetchall()
    finally:
        con.close()
    return cast(str, rows[0][0]) if rows else "unknown"


class Bench:
    """One dataset: the layouts built from it, and the workloads measured on each."""

    def __init__(
        self,
        sources: list[str],
        image: str,
        label: str,
        layouts: tuple[str, ...],
        skip: set[str],
    ) -> None:
        self.sources: list[str] = sources
        self.image: str = image
        self.label: str = label
        self.layouts: tuple[str, ...] = layouts
        self.skip: set[str] = skip
        self.cores: int = os.cpu_count() or 1
        # A row's id is its row number over all files, the same number optimize() gives it.
        self.file_rows: list[int] = [footer(file).num_rows for file in sources]
        self.rows: int = sum(self.file_rows)
        self.size_threshold: int = 0  # median size: "size >= it" keeps half
        self.width_threshold: int | None = None  # median width; None if all equal
        self.class_value: object = 0  # the most common label
        self.sample_ids: list[int] = []  # the ids "fetch 100 ids" asks for
        self.selection: Selection | None = None  # set when the "index" layout is used
        self.labels: list[int | None] = []
        self.position: dict[int, int] = {}

    def choose_workloads(self) -> None:
        con = open_connection(self.cores)
        try:
            width = f"image_metadata({self.image}).width"
            size, median_width, widths = cast(
                "tuple[int, int, int]",
                con.execute(
                    f"SELECT quantile_disc(octet_length({self.image}), 0.5), "
                    + f"quantile_disc({width}, 0.5), count(DISTINCT {width}) "
                    + f"FROM {table(self.sources)}"
                ).fetchone(),
            )
            row = cast(
                "tuple[object, ...]",
                con.execute(
                    f"SELECT {self.label} FROM {table(self.sources)} GROUP BY 1 "
                    + "ORDER BY count(*) DESC, 1 LIMIT 1"
                ).fetchone(),
            )
        finally:
            con.close()
        self.size_threshold = size
        self.width_threshold = median_width if widths > 1 else None
        self.class_value = row[0]
        self.sample_ids = sorted(
            random.Random(SEED + 4).sample(range(self.rows), min(100, self.rows))
        )

    def file_starts(self, files: list[str]) -> dict[str, int]:
        starts: dict[str, int] = {}
        start = 0
        for file, count in zip(files, self.file_rows, strict=True):
            starts[file] = start
            start += count
        return starts

    def fetch(
        self, con: Con, layout: str, files: list[str], ids: list[int]
    ) -> list[Row]:
        if not ids:
            return []
        if layout == "index":
            return self.fetch_index(con, ids)
        if layout != "original":
            wanted = ", ".join(map(str, ids))
            return con.execute(
                f"SELECT id, {self.image}, {self.label} FROM {table(files)} "
                + f"WHERE id IN ({wanted})"
            ).fetchall()
        # The original has no id: a row is its file and its row number inside that file.
        starts = self.file_starts(files)
        parts: list[str] = []
        params: list[object] = []
        for (file, start), count in zip(starts.items(), self.file_rows, strict=True):
            inside = [i - start for i in ids if start <= i < start + count]
            if inside:
                wanted = ", ".join(map(str, inside))
                parts.append(f"(filename = ? AND file_row_number IN ({wanted}))")
                params.append(file)
        rows = con.execute(
            f"SELECT file_row_number, filename, {self.image}, {self.label} "
            + f"FROM {table(files, ', file_row_number = true, filename = true')} "
            + f"WHERE {' OR '.join(parts)}",
            params,
        ).fetchall()
        return [
            (cast(int, row[0]) + starts[cast(str, row[1])], cast(bytes, row[2]), row[3])
            for row in rows
        ]

    def fetch_index(self, con: Con, ids: list[int]) -> list[Row]:
        """Read these ids the way duckroom.open(index).fetch() does: through DuckDB."""
        assert self.selection is not None
        selection = self.selection
        by_file: dict[int, list[int]] = {}
        for image_id in set(ids):
            number = bisect_right(selection.bases, image_id) - 1
            by_file.setdefault(number, []).append(image_id - selection.bases[number])
        found: dict[int, bytes] = {}
        for number, rows in by_file.items():
            result = con.execute(
                f"SELECT file_row_number, {selection.image_sql} "
                + "FROM read_parquet(?, file_row_number = true) "
                + "WHERE file_row_number IN (SELECT unnest(?::BIGINT[]))",
                [selection.files[number], rows],
            ).fetchall()
            for row, data in result:  # pyright: ignore[reportAny]
                if data is not None:
                    found[selection.bases[number] + cast(int, row)] = cast(bytes, data)
        images: list[Row] = []
        for image_id in ids:
            if image_id not in found:
                raise ValueError(f"Image {image_id} has no bytes")
            label = self.labels[self.position[image_id]]
            images.append((image_id, found[image_id], label))
        return images

    def ids_where(
        self,
        con: Con,
        layout: str,
        files: list[str],
        condition: str,
        params: list[object] | None = None,
    ) -> list[int]:
        if layout != "original":
            rows = con.execute(
                f"SELECT id FROM {table(files)} WHERE {condition} ORDER BY id",
                params or [],
            ).fetchall()
            return [cast(int, row[0]) for row in rows]
        starts = self.file_starts(files)
        rows = con.execute(
            "SELECT file_row_number, filename "
            + f"FROM {table(files, ', file_row_number = true, filename = true')} "
            + f"WHERE {condition}",
            params or [],
        ).fetchall()
        return sorted(cast(int, row[0]) + starts[cast(str, row[1])] for row in rows)

    def class_ids(self, con: Con, layout: str, files: list[str]) -> list[int]:
        return self.ids_where(
            con, layout, files, f"{self.label} = ?", [self.class_value]
        )

    def condition(self, layout: str, kind: str) -> str:
        if kind == "size":
            column = f"octet_length({self.image})" if layout == "original" else "size"
            return f"{column} >= {self.size_threshold}"
        column = (
            f"image_metadata({self.image}).width" if layout == "original" else "width"
        )
        return f"{column} >= {self.width_threshold}"

    def sql(self, kind: str, layout: str, files: list[str]) -> str:
        source = table(files)
        if kind in ("filter_by_size", "filter_by_width"):
            suffix = kind.removeprefix("filter_by_")
            return (
                f"SELECT count(*) FROM {source} WHERE {self.condition(layout, suffix)}"
            )
        if kind == "count_by_label":
            return f"SELECT {self.label}, count(*) FROM {source} GROUP BY 1 ORDER BY 1"
        if kind == "find_duplicates":
            digest = "md5" if layout != "original" else f"md5({self.image})"
            return (
                f"SELECT count(*) FROM (SELECT {digest} AS h FROM {source} "
                + "GROUP BY h HAVING count(*) > 1)"
            )
        if layout == "original":
            return (
                "SELECT meta.format, meta.width, meta.height, count(*) FROM "
                + f"(SELECT image_metadata({self.image}) AS meta FROM {source}) "
                + "GROUP BY ALL ORDER BY ALL"
            )
        return (
            f"SELECT format, width, height, count(*) FROM {source} "
            + "GROUP BY ALL ORDER BY ALL"
        )

    def build(
        self, pattern: str, tmp: Path, reps: int, rows_per_group: int | None
    ) -> tuple[dict[str, list[str]], Raw]:
        raw: Raw = []
        built: dict[str, list[str]] = {"original": self.sources}
        needs_optimized = (
            "optimized" in self.layouts or "optimized_no_page_index" in self.layouts
        )
        if needs_optimized:
            for rep in range(-1, reps):
                target = tmp / f"run{rep}"
                elapsed = timed(
                    lambda: optimize(pattern, out=target, row_group_size=rows_per_group)
                )
                if rep >= 0:
                    put(raw, "run_optimize", self.cores, "optimized", rep, elapsed)
                shutil.rmtree(target)
            built["optimized"] = [
                str(file)
                for file in optimize(
                    pattern, out=tmp / "optimized", row_group_size=rows_per_group
                ).files
            ]
        if "optimized_no_page_index" in self.layouts:
            built["optimized_no_page_index"] = [
                self.write_without_index(file, tmp / f"no_index-{n}.parquet")
                for n, file in enumerate(built["optimized"])
            ]
        if "index" in self.layouts:
            index_path = tmp / "index.parquet"
            for rep in range(-1, reps):
                target = tmp / f"index-run{rep}.parquet"
                elapsed = timed(lambda: write_index(pattern, out=target))
                if rep >= 0:
                    put(raw, "run_index", self.cores, "index", rep, elapsed)
                if rep == reps - 1:
                    target.replace(index_path)  # keep the last timed index
                else:
                    target.unlink()
            built["index"] = [str(index_path)]
            self.selection = open_selection(index_path)
            self.labels = self.selection.labels
            self.position = {
                image_id: position
                for position, image_id in enumerate(self.selection.ids)
            }
        return {layout: built[layout] for layout in self.layouts}, raw

    def write_without_index(self, file: str, out: Path) -> str:
        rows = pq.read_table(file)  # pyright: ignore[reportUnknownMemberType]
        pq.write_table(  # pyright: ignore[reportUnknownMemberType]
            rows,
            out,
            compression="none",
            use_dictionary=False,
            row_group_size=footer(file).row_group(0).num_rows,
            write_page_index=False,
            # Without this, every image is stored three times (value, min, max).
            write_statistics=statistics_columns(rows.schema),
            data_page_size=1,
            write_batch_size=1,
        )
        return str(out)

    def check(self, files: dict[str, list[str]]) -> Raw:
        """Stop if a layout differs, and return the row counts of the result workloads."""
        if max(total_bytes(p) for p in files.values()) > memory_limit():
            ids = sorted(
                random.Random(SEED + 5).sample(range(self.rows), min(200, self.rows))
            )
            print("check: 200 random rows (files larger than half the RAM)")
        else:
            ids = list(range(self.rows))
        found: list[list[Row]] = []
        for layout in self.layouts:
            assert sum(footer(f).num_rows for f in files[layout]) == self.rows
            con = open_connection(1)
            found.append(sorted(self.fetch(con, layout, files[layout], ids)))
            con.close()
        assert all(rows == found[0] for rows in found), "layouts have different rows"

        matched: dict[str, dict[str, int]] = defaultdict(dict)
        for layout, paths in files.items():
            con = open_connection(self.cores)
            checks: dict[str, int] = {}
            names = ["filter_by_size"]
            if self.width_threshold is not None:
                names.append("filter_by_width")
            for name in names:
                checks[name] = self.scalar(con, self.sql(name, layout, paths))
            checks["class_subset_32"] = len(self.class_ids(con, layout, paths))
            checks["find_duplicates"] = self.scalar(
                con, self.sql("find_duplicates", layout, paths)
            )
            checks["dataset_stats"] = len(
                con.execute(self.sql("dataset_stats", layout, paths)).fetchall()
            )
            checks["fetch_100_ids"] = len(
                self.fetch(con, layout, paths, self.sample_ids)
            )
            con.close()
            for name, value in checks.items():
                matched[name][layout] = value
        raw: Raw = []
        for name, by_layout in matched.items():
            assert len(set(by_layout.values())) == 1, f"{name}: {by_layout}"
            for layout, value in by_layout.items():
                put_m(raw, name, 0, layout, 0, float(value))
        return raw

    def scalar(self, con: Con, sql: str) -> int:
        row = con.execute(sql).fetchone()
        assert row is not None
        return cast(int, row[0])

    def actions(
        self, layout: str, files: list[str], batches: list[list[int]], flat: list[int]
    ) -> dict[str, Run]:
        def query(sql: str) -> Run:
            return lambda con: con.execute(sql).fetchall()

        def epoch(con: Con, decoding: bool) -> None:
            for batch in batches:
                rows = self.fetch(con, layout, files, batch)
                assert len(rows) == len(batch)
                if decoding:
                    for _, blob, _ in rows:
                        decode(blob)

        def class_subset(con: Con) -> list[Row]:
            ids = self.class_ids(con, layout, files)
            chosen = random.Random(SEED + 2).sample(ids, min(32, len(ids)))
            return self.fetch(con, layout, files, chosen)

        def filter_then_epoch(con: Con) -> None:
            ids = self.ids_where(con, layout, files, self.condition(layout, "size"))
            random.Random(SEED + 3).shuffle(ids)
            for i in range(0, len(ids), BATCH):
                self.fetch(con, layout, files, ids[i : i + BATCH])

        def sequential(con: Con) -> None:
            if layout == "index":
                # The index has no image column: read the original files, in their order.
                assert self.selection is not None
                sql = (
                    f"SELECT {self.selection.image_sql}, {self.label} "
                    + f"FROM {table(list(self.selection.files))}"
                )
            else:
                sql = f"SELECT {self.image}, {self.label} FROM {table(files)}"
            con.execute(sql).fetchall()

        names = ["filter_by_size", "find_duplicates", "dataset_stats", "count_by_label"]
        if self.width_threshold is not None:
            names.append("filter_by_width")
        found: dict[str, Run] = {
            name: query(self.sql(name, layout, files)) for name in names
        }
        found.update(
            class_subset_32=class_subset,
            fetch_100_ids=lambda con: self.fetch(con, layout, files, self.sample_ids),
            fetch_1_image=lambda con: [
                self.fetch(con, layout, files, [i]) for i in flat[:50]
            ],
            sequential_read_all_images=sequential,
            random_epoch_read=lambda con: epoch(con, False),
            filter_then_epoch=filter_then_epoch,
            random_epoch_read_decode_resize=lambda con: epoch(con, True),
        )
        return found

    def measure_time(
        self, files: dict[str, list[str]], batches: list[list[int]], reps: int
    ) -> Raw:
        raw: Raw = []
        order = random.Random(SEED + 1)
        flat = [i for batch in batches for i in batch]
        names = [
            name
            for name in WORKLOADS
            if (name != "filter_by_width" or self.width_threshold is not None)
            and name not in self.skip
        ]
        threads_list = [self.cores, 1] if self.cores > 1 else [1]
        # rep -1 fills the OS page cache, which only matters when the files fit in RAM.
        warm = (
            -1 if all(total_bytes(p) <= memory_limit() for p in files.values()) else 0
        )
        for threads in threads_list:
            for rep in range(warm, reps):
                cells = [(layout, name) for layout in self.layouts for name in names]
                order.shuffle(cells)
                for layout, name in cells:
                    # A new connection: nothing DuckDB cached for another cell helps this one.
                    con = open_connection(threads)
                    action = self.actions(layout, files[layout], batches, flat)[name]
                    value = timed(lambda: action(con)) / SCALES.get(name, 1)
                    con.close()
                    if rep >= 0:
                        put(raw, name, threads, layout, rep, value)
                print(f"threads={threads} repeat {rep + 1}/{reps}", flush=True)
        return raw

    def measure_http(
        self, files: dict[str, list[str]], batches: list[list[int]], threads: int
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
        for layout in self.layouts:
            url = [
                f"http://127.0.0.1:{server.server_port}/{layout}-{n}.parquet"
                for n in range(len(files[layout]))
            ]
            actions = self.actions(layout, url, batches, flat)
            tasks: list[tuple[str, int, Run]] = [
                (name, 0, actions[name]) for name in HTTP_QUERIES
            ]
            if layout != "index":
                # An index reads local files only, so HTTP fetch would count zero bytes.

                def read(ids: list[int]) -> Run:
                    return lambda con: self.fetch(con, layout, url, ids)

                tasks += [
                    ("class_subset_32", 0, actions["class_subset_32"]),
                    ("fetch_100_ids", 0, actions["fetch_100_ids"]),
                    *(("fetch_1_image", n, read([i])) for n, i in enumerate(flat[:20])),
                    *(
                        ("fetch_batch_of_32", n, read(batch))
                        for n, batch in enumerate(batches[:20])
                    ),
                    # One connection for the whole epoch: DuckDB may reuse what it read.
                    ("random_epoch_read", 0, actions["random_epoch_read"]),
                ]
            for name, rep, action in tasks:
                con = open_connection(threads)
                Counter.gets = Counter.sent = 0
                action(con)
                con.close()
                put_m(
                    raw,
                    name,
                    threads,
                    layout,
                    rep,
                    Counter.sent / 1e6,
                    "http_bytes",
                    "MB",
                )
                put_m(
                    raw,
                    name,
                    threads,
                    layout,
                    rep,
                    Counter.gets,
                    "http_requests",
                    "GET",
                )
        server.shutdown()
        return raw

    def layout_rows(self, files: dict[str, list[str]]) -> Raw:
        raw: Raw = []
        for layout, paths in files.items():
            mds = [footer(file) for file in paths]
            for name, unit, value in (
                ("file_size", "MB", total_bytes(paths) / 1e6),
                ("footer_size", "KB", sum(md.serialized_size for md in mds) / 1e3),
                ("row_groups", "count", sum(md.num_row_groups for md in mds)),
                ("columns", "count", mds[0].num_columns),
            ):
                put_m(raw, name, 0, layout, 0, value, "layout", unit)
        return raw

    def measure_ram(self, batches: list[list[int]], reps: int) -> Raw:
        raw: Raw = []
        sql = f"SELECT {self.image}, {self.label} FROM {table(self.sources)}"
        for rep in range(reps):
            con = open_connection(self.cores)
            kept: list[tuple[bytes, object]] = []
            elapsed = timed(lambda: kept.extend(con.execute(sql).fetchall()))
            put(raw, "load_all_to_ram_once", self.cores, "original", rep, elapsed)
            # Copy the image bytes: a list lookup alone would not read the image data.
            elapsed = timed(
                lambda: [
                    [(memoryview(kept[i][0]).tobytes(), kept[i][1]) for i in batch]
                    for batch in batches
                ]
            )
            put(raw, "random_epoch_from_ram", self.cores, "original", rep, elapsed)
            con.close()
        return raw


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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="parquet file or quoted glob of shards")
    parser.add_argument("--out", type=Path, required=True, help="folder for CSVs")
    parser.add_argument("--reps", type=int, default=10, help="repeats per workload")
    parser.add_argument("--image", default="image.bytes", help="image column")
    parser.add_argument("--label", default="labels", help="label column")
    parser.add_argument("--row-group-size", type=int, default=0, help="row group")
    parser.add_argument(
        "--layouts", default=",".join(ALL_LAYOUTS[:-1]), help=", ".join(ALL_LAYOUTS)
    )
    parser.add_argument("--skip", default="", help="comma list of workloads to skip")
    args = parser.parse_args()

    chosen = tuple(split_list(cast(str, args.layouts)))
    if "original" not in chosen or not set(chosen) <= set(ALL_LAYOUTS):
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
    out = cast(Path, args.out)
    bench = Bench(sources, cast(str, args.image), cast(str, args.label), chosen, skip)
    bench.choose_workloads()

    ids = list(range(bench.rows))
    random.Random(SEED).shuffle(ids)
    batches = [ids[i : i + BATCH] for i in range(0, bench.rows, BATCH)]

    raw: Raw = []
    with tempfile.TemporaryDirectory() as temporary:
        files, build_rows = bench.build(pattern, Path(temporary), reps, rows_per_group)
        raw += build_rows
        raw += bench.check(files)
        raw += bench.layout_rows(files)
        http_safe = all(
            total_bytes(paths) <= memory_limit() for paths in files.values()
        )
        if http_safe:
            raw += bench.measure_http(files, batches, bench.cores)
        else:
            print("measure_http skipped: files larger than half the RAM", flush=True)
        raw += bench.measure_time(files, batches, reps)
        ram_measured = total_bytes(sources) <= memory_limit()
        if ram_measured:
            raw += bench.measure_ram(batches, reps)
        else:
            print("measure_ram skipped: files larger than half the RAM", flush=True)

    out.mkdir(parents=True, exist_ok=True)
    write_csv(
        out / "raw.csv",
        ["workload", "threads", "layout", "metric", "unit", "repeat", "value"],
        [list(row) for row in raw],
    )
    header = ["workload", "threads", "metric", "unit", "repeats"]
    header += [f"{layout}_{s}" for layout in chosen for s in ("median", "min", "max")]
    reference = speedup_layout(chosen)
    ratio_column = (
        f"original_over_{reference}" if reference else "original_over_optimized"
    )
    write_csv(
        out / "comparison.csv",
        [*header, ratio_column],
        summarize(raw, chosen, reference),
    )
    cpu = (
        subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
        ).strip()
        if platform.system() == "Darwin"
        else platform.processor()
    )
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    env: list[tuple[str, object]] = [
        ("date", time.strftime("%Y-%m-%d")),
        ("file", ", ".join(Path(file).name for file in sources)),
        ("rows", bench.rows),
        ("cpu", cpu),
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
        ("batches_per_epoch", len(batches)),
        ("size_threshold_bytes", bench.size_threshold),
        ("width_threshold", bench.width_threshold or "none"),
        ("class_subset_label", bench.class_value),
        ("decode_size", f"{SIZE}x{SIZE}"),
        ("decode_processes", 1),
        ("row_group_size", rows_per_group or "auto"),
        ("layouts", ",".join(chosen)),
        ("skipped_workloads", ",".join(sorted(skip)) or "none"),
        ("repeats", reps),
        ("seed", SEED),
        (
            "os_page_cache",
            (
                "warm"
                if total_bytes(sources) <= memory_limit()
                else "cold, larger than RAM"
            ),
        ),
        ("http_measured", "yes" if http_safe else "no, files larger than half RAM"),
        ("ram_measured", "yes" if ram_measured else "no, files larger than half RAM"),
    ]
    write_csv(out / "environment.csv", ["setting", "value"], [[k, v] for k, v in env])


if __name__ == "__main__":
    main()
