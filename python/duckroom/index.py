"""Build an in-memory index: one row per image with its metadata and its place in the original file.

The index is a pyarrow.Table kept in memory, so no file is written. SQL can filter it by
registering the table in DuckDB, and Selection.fetch() reads images from the original files.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import cast

import duckdb
import pyarrow as pa

from duckroom.cache import Cached, file_stamp, norm_path
from duckroom.connection import connect
from duckroom.pages import Location, locate
from duckroom.selection import Selection
from duckroom.source import Source, find_files, open_source, quote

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
_CACHE: Cached[CacheKey, Selection] = Cached()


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
    cached Selection, until a file is added, removed, or changed in size or modification time.
    The original files are only read. Every parquet
    compression works; with Snappy or no compression, images can later be read without the
    rest of their page.
    """
    names = None if classes is None else tuple(classes)
    key: CacheKey = (norm_path(path), image, label, names)
    version = tuple((file, *file_stamp(file)) for file in find_files(path))
    return _CACHE.get(key, version, lambda: build_index(path, image, label, names))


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
        # Taken before the files are read, so a change during the scan is noticed.
        stamps = tuple(file_stamp(file) for file in source.files)
        table, bases = build_table(con, source)
    finally:
        con.close()
    return Selection(
        table=table,
        ids=tuple(range(table.num_rows)),
        label_column=source.label,
        classes=None if source.classes is None else tuple(source.classes),
        splits=tuple(source.splits),
        files=tuple(source.files),
        stamps=stamps,
        bases=tuple(bases),
        image_sql=source.image_sql,
    )


def build_table(
    con: duckdb.DuckDBPyConnection, source: Source
) -> tuple[pa.Table, list[int]]:
    """Run one query over every file and return its rows as an Arrow table."""
    branches: list[str] = []
    params: list[object] = []
    base = 0
    bases: list[int] = []
    places: list[tuple[int, str, Location]] = []
    for number, (file, split) in enumerate(source.files.items()):
        # Each file gets its own SELECT: its rows start at base, and its number is a constant.
        branches.append(branch_sql(source))
        params.extend([base, number, split, file])
        bases.append(base)
        rows = con.execute("SELECT count(*) FROM read_parquet(?)", [file]).fetchall()
        base += cast(int, rows[0][0])
        found = locate(file, source.image_path)
        places.extend((number, md5, place) for md5, place in found.items())

    label = label_column_sql(source)
    query = f"""
        SELECT id, file, split{label}, size, md5,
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
    return table, bases


def places_table(places: list[tuple[int, str, Location]]) -> pa.Table:
    """Return the location of each image as a table, with its file number and its md5."""
    columns: dict[str, pa.Int32Array | pa.Int64Array | pa.StringArray] = {
        "file": pa.array([number for number, _, _ in places], pa.int32()),
        "md5": pa.array([md5 for _, md5, _ in places], pa.string()),
    }
    for field, name in enumerate(Location._fields):
        values = [place[field] for _, _, place in places]
        if name == "codec":
            columns[name] = pa.array(values, pa.string())
        else:
            columns[name] = pa.array(values, pa.int64())
    return pa.table(columns)


def label_column_sql(source: Source) -> str:
    """Return the label select item with its leading comma, or empty without a label."""
    return "" if source.label is None else f", {quote(source.label)}"


def branch_sql(source: Source) -> str:
    """Return the SELECT for one file: one row per image, with its metadata as a struct."""
    image = source.image_sql
    label = label_column_sql(source)
    return f"""
        SELECT CAST(? + file_row_number AS BIGINT) AS id,
               CAST(? AS INTEGER) AS file,
               CAST(? AS VARCHAR) AS split{label},
               CAST(octet_length({image}) AS BIGINT) AS size,
               CAST(md5({image}) AS VARCHAR) AS md5,
               image_metadata({image}) AS meta
        FROM read_parquet(?, file_row_number = true)
    """
