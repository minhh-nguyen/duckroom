"""One dataset in several layouts: build them, check they agree, and time the workloads."""

# pyright: reportUnusedCallResult=false

import os
import random
import shutil
from collections import defaultdict
from functools import partial
from pathlib import Path
from typing import cast

from benchmarks.bench_common import (
    BATCH,
    SCALES,
    SEED,
    WORKLOADS,
    Con,
    Raw,
    Row,
    Run,
    decode,
    fits_in_memory,
    footer,
    memory_limit,
    open_connection,
    put,
    put_m,
    table,
    timed,
    total_bytes,
)
from duckroom import index as write_index
from duckroom import optimize
from duckroom.selection import Selection
from duckroom.selection import open as open_selection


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
        """Pick the size and width thresholds, the class and the sample ids."""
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

    def workload_names(self) -> list[str]:
        """The workloads to run: width needs different widths, skip removes some."""
        return [
            name
            for name in WORKLOADS
            if (name != "filter_by_width" or self.width_threshold is not None)
            and name not in self.skip
        ]

    # -- reading rows -------------------------------------------------------------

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
        """Read these ids with duckroom's own Selection.fetch(), so the benchmark times it."""
        assert self.selection is not None
        positions = [self.position[image_id] for image_id in ids]
        images = self.selection.fetch(positions, con=con)
        return [
            (image_id, blob, self.labels[position])
            for image_id, blob, position in zip(ids, images, positions, strict=True)
        ]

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

    # -- SQL ----------------------------------------------------------------------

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

    # -- building and checking the layouts ----------------------------------------

    def build(
        self, pattern: str, tmp: Path, reps: int, rows_per_group: int | None
    ) -> tuple[dict[str, list[str]], Raw]:
        raw: Raw = []
        built: dict[str, list[str]] = {"original": self.sources}
        if "optimized" in self.layouts:
            for rep in range(-1, reps):
                target = tmp / f"run{rep}"
                elapsed = timed(
                    lambda target=target: optimize(
                        pattern, out=target, row_group_size=rows_per_group
                    )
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
        if "index" in self.layouts:
            index_path = tmp / "index.parquet"
            for rep in range(-1, reps):
                target = tmp / f"index-run{rep}.parquet"
                elapsed = timed(lambda target=target: write_index(pattern, out=target))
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
            for name, value in self.row_counts(layout, paths).items():
                matched[name][layout] = value
        raw: Raw = []
        for name, by_layout in matched.items():
            assert len(set(by_layout.values())) == 1, f"{name}: {by_layout}"
            for layout, value in by_layout.items():
                put_m(raw, name, 0, layout, 0, float(value))
        return raw

    def row_counts(self, layout: str, paths: list[str]) -> dict[str, int]:
        """How many rows each result workload returns on this layout."""
        con = open_connection(self.cores)
        try:
            counts: dict[str, int] = {}
            for name in ("filter_by_size", "filter_by_width", "find_duplicates"):
                if name == "filter_by_width" and self.width_threshold is None:
                    continue
                counts[name] = self.scalar(con, self.sql(name, layout, paths))
            counts["class_subset_32"] = len(self.class_ids(con, layout, paths))
            stats = con.execute(self.sql("dataset_stats", layout, paths)).fetchall()
            counts["dataset_stats"] = len(stats)
            counts["fetch_100_ids"] = len(
                self.fetch(con, layout, paths, self.sample_ids)
            )
            return counts
        finally:
            con.close()

    def scalar(self, con: Con, sql: str) -> int:
        row = con.execute(sql).fetchone()
        assert row is not None
        return cast(int, row[0])

    # -- workloads ----------------------------------------------------------------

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
        names = self.workload_names()
        threads_list = [self.cores, 1] if self.cores > 1 else [1]
        # rep -1 fills the OS page cache, which only matters when the files fit in RAM.
        warm = -1 if all(fits_in_memory(p) for p in files.values()) else 0
        for threads in threads_list:
            for rep in range(warm, reps):
                cells = [(layout, name) for layout in self.layouts for name in names]
                order.shuffle(cells)
                for layout, name in cells:
                    # A new connection: nothing DuckDB cached for another cell helps this one.
                    con = open_connection(threads)
                    action = self.actions(layout, files[layout], batches, flat)[name]
                    value = timed(partial(action, con)) / SCALES.get(name, 1)
                    con.close()
                    if rep >= 0:
                        put(raw, name, threads, layout, rep, value)
                print(f"threads={threads} repeat {rep + 1}/{reps}", flush=True)
        return raw

    def layout_rows(self, files: dict[str, list[str]]) -> Raw:
        """Size, footer, row groups and columns of each layout."""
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
