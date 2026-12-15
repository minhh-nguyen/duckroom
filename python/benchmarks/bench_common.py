"""Constants, types and small helpers shared by the benchmark modules."""

import gc
import io
import os
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import duckdb
import numpy as np
import pyarrow.parquet as pq
from PIL import Image

from duckroom.connection import connect

ALL_LAYOUTS = ("original", "optimized", "index")
ML_LAYOUT = "ml"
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


def open_connection(threads: int) -> Con:
    con = connect()
    _ = con.execute(f"SET threads = {threads}")
    return con


def table(files: list[str], extra: str = "") -> str:
    return f"read_parquet({files!r}{extra})"


def footer(file: str | Path) -> pq.FileMetaData:
    return pq.read_metadata(file)  # pyright: ignore[reportUnknownMemberType]


def total_bytes(files: list[str]) -> int:
    return sum(os.path.getsize(file) for file in files)


def memory_limit() -> int:
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2


def fits_in_memory(files: list[str]) -> bool:
    return total_bytes(files) <= memory_limit()


def split_list(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


def timed(action: Callable[[], object]) -> float:
    """Run action once and return the milliseconds it took."""
    gc.collect()
    start = time.perf_counter()
    _ = action()
    return (time.perf_counter() - start) * 1000


def put(
    raw: Raw, workload: str, threads: int, layout: str, repeat: int, ms: float
) -> None:
    raw.append((workload, threads, layout, "time", "ms", repeat, ms))


def put_m(
    raw: Raw,
    workload: str,
    threads: int,
    layout: str,
    repeat: int,
    value: float,
    metric: str = "result",
    unit: str = "rows",
) -> None:
    raw.append((workload, threads, layout, metric, unit, repeat, value))


def decode(blob: bytes) -> np.ndarray:
    image = Image.open(io.BytesIO(blob)).convert("RGB").resize((SIZE, SIZE))
    return np.asarray(image).transpose(2, 0, 1).astype("float32") / 255


def copy_bytes(blob: bytes) -> bytes:
    """Copy the bytes: a list lookup alone would not read the image data."""
    return memoryview(blob).tobytes()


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
