"""Build an in-memory index: one row per image with its metadata and its place in the original file.

The index is a pyarrow.Table kept in memory, so no file is written. SQL can filter it by
registering the table in DuckDB, and Selection.fetch() reads images from the original files.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Sequence
from typing import cast

import duckdb
import pyarrow as pa

from duckroom.connection import connect
from duckroom.pages import Location, locate
from duckroom.selection import Selection
from duckroom.source import Source, open_source, quote

# Columns index() writes itself. A label with one of these names would clash with them.
RESERVED = {
    "id",
    "file",
    "split",
    "size",
    "md5",
    "width",
    "height",
    "format",
    "device",
    "source_type",
    "meta",
    *Location._fields,
}

# One cached Selection per path and set of options, for the life of this process.
CacheKey = tuple[str, str | None, str | None, tuple[str, ...] | None]
_CACHE: dict[CacheKey, Selection] = {}
_CACHE_LOCKS: dict[CacheKey, threading.Lock] = {}
_CACHE_LOCK = threading.Lock()


def cache_key(
    path: str | os.PathLike[str],
    image: str | None,
    label: str | None,
    classes: tuple[str, ...] | None,
) -> CacheKey:
    """Return the cache key: the absolute path and the options that change the index."""
    normalized = os.path.abspath(os.path.expanduser(str(os.fspath(path))))
    return normalized, image, label, classes


def key_lock(key: CacheKey) -> threading.Lock:
    """Return the lock for one cache key, so the same path is built only once."""
    with _CACHE_LOCK:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CACHE_LOCKS[key] = lock
        return lock


def index(
    path: str | os.PathLike[str],
    *,
    image: str | None = None,
    label: str | None = None,
    classes: Sequence[str] | None = None,
) -> Selection:
    """Scan a local parquet dataset and return its in-memory index.

    path is a folder, a glob or one file; every split is indexed, in the order of the files.
    The first call for a path with the same options scans the files; later calls return the
    cached Selection without scanning again. The original files are only read. Every parquet
    compression works; with Snappy or no compression, images can later be read without the
    rest of their page.
    """
    names = None if classes is None else tuple(classes)
    key = cache_key(path, image, label, names)
    with key_lock(key):
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        selection = build_index(path, image, label, names)
        _CACHE[key] = selection
        return selection


def build_index(
    path: str | os.PathLike[str],
    image: str | None,
    label: str | None,
    classes: Sequence[str] | None,
) -> Selection:
    """Scan the files once and return the Selection to cache."""
    con = connect()
    try:
        source = open_source(con, path, image, label, classes)
        if source.label is not None and source.label.lower() in RESERVED:
            raise ValueError(
                f"The label column {source.label!r} clashes with an index column; "
                + "rename it first"
            )
        table, bases, codecs = build_table(con, source)
    finally:
        con.close()
    return Selection(
        table=table,
        ids=tuple(range(table.num_rows)),
        label_column=source.label,
        classes=None if source.classes is None else tuple(source.classes),
        splits=tuple(source.splits),
        files=tuple(source.files),
        bases=tuple(bases),
        codecs=tuple(codecs),
        image_sql=source.image_sql,
    )


def build_table(
    con: duckdb.DuckDBPyConnection, source: Source
) -> tuple[pa.Table, list[int], list[str]]:
    """Run one query over every file and return its rows as an Arrow table."""
    branches: list[str] = []
    params: list[object] = []
    base = 0
    bases: list[int] = []
    codecs: list[str] = []
    places: list[tuple[int, str, Location]] = []
    for number, (file, split) in enumerate(source.files.items()):
        # Each file gets its own SELECT: its rows start at base, and its number is a constant.
        branches.append(branch_sql(source))
        params.extend([base, number, split, file])
        bases.append(base)
        rows = con.execute("SELECT count(*) FROM read_parquet(?)", [file]).fetchall()
        base += cast(int, rows[0][0])
        codec, found = locate(file, source.image_path)
        codecs.append(codec)
        places.extend((number, md5, place) for md5, place in found.items())

    label_column = f", {quote(source.label)}" if source.label is not None else ""
    query = f"""
        SELECT id, file, split{label_column}, size, md5,
               CAST(meta.width AS INTEGER) AS width,
               CAST(meta.height AS INTEGER) AS height,
               CAST(meta.format AS VARCHAR) AS format,
               CAST(meta.device AS VARCHAR) AS device,
               CAST(meta.source_type AS VARCHAR) AS source_type,
               {", ".join(Location._fields)}
        FROM ({" UNION ALL ".join(branches)})
        -- The md5 joins an image to its place, so a place always holds the right bytes.
        LEFT JOIN places USING (file, md5)
        ORDER BY id
    """
    _ = con.register("places", places_table(places))
    table = cast(pa.Table, con.sql(query, params=params).to_arrow_table())
    return table, bases, codecs


def places_table(places: list[tuple[int, str, Location]]) -> pa.Table:
    """Return the location of each image as a table, with its file number and its md5."""
    columns: dict[str, pa.Int32Array | pa.Int64Array | pa.StringArray] = {
        "file": pa.array([number for number, _, _ in places], pa.int32()),
        "md5": pa.array([md5 for _, md5, _ in places], pa.string()),
    }
    for field, name in enumerate(Location._fields):
        columns[name] = pa.array([place[field] for _, _, place in places], pa.int64())
    return pa.table(columns)


def branch_sql(source: Source) -> str:
    """Return the SELECT for one file: one row per image, with its metadata as a struct."""
    image = source.image_sql
    label = f", {quote(source.label)}" if source.label is not None else ""
    return f"""
        SELECT CAST(? + file_row_number AS BIGINT) AS id,
               CAST(? AS INTEGER) AS file,
               CAST(? AS VARCHAR) AS split{label},
               CAST(octet_length({image}) AS BIGINT) AS size,
               CAST(md5({image}) AS VARCHAR) AS md5,
               image_metadata({image}) AS meta
        FROM read_parquet(?, file_row_number = true)
    """
