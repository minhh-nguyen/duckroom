"""Write an index: one row per image with its metadata and its place in the original file.

The index is a normal parquet file without image bytes, so SQL can filter it without the
extension.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Sequence
from pathlib import Path

import duckdb
import pyarrow as pa

from duckroom.connection import connect
from duckroom.pages import Location, locate
from duckroom.source import INDEX_KEY, Source, open_source, quote

INDEX_VERSION = 3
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
FOOTER_TAIL = 8  # 4 bytes of footer length, then the magic b"PAR1"


def index(
    path: str | os.PathLike[str],
    *,
    out: str | os.PathLike[str],
    image: str | None = None,
    label: str | None = None,
    classes: Sequence[str] | None = None,
) -> Path:
    """Write the index of a local parquet dataset to out, and return its path.

    path is a folder, a glob or one file; every split is indexed, in the order of the files.
    out must not exist yet. The original files are only read. Every parquet compression works;
    with Snappy or no compression, images can later be read without the rest of their page.
    """
    target = Path(os.fspath(out))
    if target.exists():
        raise FileExistsError(
            f"{str(target)!r} already exists; remove it or pick another"
        )
    con = connect()
    try:
        source = open_source(con, path, image, label, classes)
        if source.label is not None and source.label.lower() in RESERVED:
            raise ValueError(
                f"The label column {source.label!r} clashes with an index column; "
                + "rename it first"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        write_index(con, source, target)
    finally:
        con.close()
    return target


def write_index(con: duckdb.DuckDBPyConnection, source: Source, target: Path) -> None:
    """Run one COPY that writes every image's row, with the file record in the metadata."""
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
        base += int(rows[0][0])  # pyright: ignore[reportAny]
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
    record = json.dumps(
        {
            "version": INDEX_VERSION,
            # base: the id of the file's first image, to find a row in the original file.
            "files": [
                {**file_record(file, target.parent), "base": base, "codec": codec}
                for file, base, codec in zip(source.files, bases, codecs, strict=True)
            ],
            "image": source.image_sql,
            "classes": source.classes,
            "label": source.label,
        }
    )
    # DuckDB writes the metadata in the COPY itself; quotes in the JSON are doubled for SQL.
    kv = record.replace("'", "''")
    out_path = str(target).replace("'", "''")
    _ = con.execute(
        f"COPY ({query}) TO '{out_path}' (FORMAT parquet, COMPRESSION zstd, KV_METADATA {{'{INDEX_KEY}': '{kv}'}})",
        params,
    )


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


def file_record(file: str, folder: Path) -> dict[str, object]:
    """Describe one original file: its path from the index, its size and its footer's hash.

    The footer holds the schema and the row groups. If it changes, the positions in the file
    no longer match the index, so open() refuses the index.
    """
    with open(file, "rb") as handle:
        _ = handle.seek(-FOOTER_TAIL, os.SEEK_END)
        tail = handle.read(FOOTER_TAIL)
        if tail[4:] != b"PAR1":
            raise ValueError(f"{file!r} is not a parquet file")
        length = int.from_bytes(tail[:4], "little")
        _ = handle.seek(-(FOOTER_TAIL + length), os.SEEK_END)
        footer = handle.read(length)
    return {
        "path": os.path.relpath(file, folder),
        "size": os.path.getsize(file),
        "footer_sha256": hashlib.sha256(footer).hexdigest(),
    }
