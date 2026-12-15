from __future__ import annotations

import glob
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import duckdb

from duckroom.connection import connect
from duckroom.source import Source, open_source, split_name

if TYPE_CHECKING:
    import pyarrow as pa

VERSION = "0.1.1"

# The columns optimize() adds. A name already in the file is an error, not an overwrite.
METADATA_COLUMNS = (
    "id",
    "width",
    "height",
    "format",
    "size",
    "md5",
    "device",
    "source_type",
)

# Names used inside the query only; the prefix keeps them apart from the input's columns.
ROW = "__duckroom_row"
META = "__duckroom_meta"
BATCH = "__duckroom_batch"

# Arrow type -> the dtype string the datasets library writes in its metadata.
DATASET_DTYPE = {
    "int32": "int32",
    "int64": "int64",
    "string": "string",
    "bool": "bool",
    "double": "float64",
    "float": "float32",
}


@dataclass(frozen=True)
class OptimizedDataset:
    """The files optimize() wrote, and where they point."""

    files: list[str]
    split: str
    image_sql: str  # SQL expression for the image bytes
    label: str | None  # label column, if there is one
    classes: list[str] | None  # class names, in the order of the integer labels


def optimize(
    path: str | os.PathLike[str],
    *,
    out: str | os.PathLike[str],
    split: str | None = None,
    image: str | None = None,
    label: str | None = None,
    classes: Sequence[str] | None = None,
    row_group_size: int | None = None,
) -> OptimizedDataset:
    """Rewrite a local parquet dataset so a query can fetch one image, not a row group.

    path is a folder of parquet files, a glob or one file. out is a folder that receives
    new files named like train-00000-of-00003.parquet; the input is only read, and a
    folder that already has files of the same split is an error. split names the one split to write, and is
    required when path holds several of them. image, label and classes name the columns,
    when the ones found automatically are wrong. row_group_size is the number of rows in a row
    group; by default it follows the size of an image, see auto_row_group_size().

    Every image keeps its bytes, and gains columns: id (sorted, unique over all the
    files written), width, height, format, size, md5, device and source_type. A query
    can then filter on those without reading an image, and fetch a batch with
    WHERE id IN (...).
    """
    con = connect()
    try:
        source = open_source(con, path, image, label, classes)
        # DuckDB compares column names without case: "ID" and "id" are the same column.
        reserved = {*METADATA_COLUMNS, ROW, META}
        clash = [name for name in source.columns if name.lower() in reserved]
        if clash:
            raise ValueError(
                f"The input already has the columns {clash}; optimize() writes its own, "
                + "so rename or drop them first"
            )
        if split is None and len(source.splits) > 1:
            raise ValueError(
                f"Several splits {source.splits}; pass split=... to write one at a time"
            )
        if split is not None and split not in source.splits:
            raise ValueError(f"No split {split!r}; the splits are {source.splits}")
        split = split or source.splits[0]
        files = write(con, source, os.fspath(out), split, row_group_size)
        return OptimizedDataset(
            files, split, source.image_sql, source.label, source.classes
        )
    finally:
        con.close()


def write(
    con: duckdb.DuckDBPyConnection,
    source: Source,
    out: str,
    split: str,
    row_group_size: int | None,
) -> list[str]:
    """Write one file per input file, one batch at a time, to fit a large dataset."""
    import pyarrow.parquet as pq

    marker: dict[str, object] = {
        "version": VERSION,
        "optimized": True,
        "image": source.image_sql,
        "label": source.label,
        "classes": source.classes,
        "split": split,
    }
    # A file without rows has no batch to write; counting it would leave a gap in the shards.
    selected = [
        file
        for file, name in source.files.items()
        if name == split and pq.read_metadata(file).num_rows > 0
    ]
    os.makedirs(out, exist_ok=True)
    refuse_existing(out, split)
    # The split stays readable from the name, so audit() and optimize() can open the output.
    targets = [
        os.path.join(out, f"{split}-{index:05d}-of-{len(selected):05d}.parquet")
        for index in range(len(selected))
    ]
    # Every file gets its real name only once all are complete: an error leaves no partial output.
    partial = [target + ".tmp" for target in targets]
    try:
        base = 0
        for file, out_file in zip(selected, partial, strict=True):
            base += write_file(
                con, source, file, out_file, base, marker, row_group_size
            )
        for temporary, target in zip(partial, targets, strict=True):
            os.replace(temporary, target)
    finally:
        for temporary in partial:
            if os.path.exists(temporary):
                os.remove(temporary)
    return targets


def refuse_existing(out: str, split: str) -> None:
    """Raise if out already holds files of this split, which the new ones would mix with."""
    # casefold: on macOS and Windows, "Train" and "train" are the same file name.
    existing = [
        file
        for file in sorted(glob.glob(os.path.join(glob.escape(out), "*.parquet")))
        if split_name(file).casefold() == split.casefold()
    ]
    if existing:
        raise FileExistsError(
            f"{out!r} already has files of the split {split!r}: {existing}; "
            + "pass another out folder or remove them first"
        )


def write_file(
    con: duckdb.DuckDBPyConnection,
    source: Source,
    file: str,
    out_file: str,
    base: int,
    marker: dict[str, object],
    row_group_size: int | None,
) -> int:
    """Write one input file to out_file, with ids from base on, and return its row count."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = 0
    row_group_size = row_group_size or auto_row_group_size(file)
    schema: pa.Schema | None = None
    writer: pq.ParquetWriter | None = None
    try:
        for batch in pq.ParquetFile(file).iter_batches(batch_size=row_group_size):
            # ROW: DuckDB does not promise the order of an Arrow scan. Without it the
            # ids are right but attached to the wrong images, and nothing says so.
            row_numbers = pa.array(list(range(len(batch))), type=pa.int64())
            batch = batch.append_column(ROW, row_numbers)
            _ = con.register(BATCH, batch)
            table = cast(
                "pa.Table",
                con.sql(
                    f"""
                SELECT CAST({base + rows} + {ROW} AS BIGINT) AS id,
                       * EXCLUDE ({ROW}, {META}),
                       CAST({META}.width AS INTEGER) AS width,
                       CAST({META}.height AS INTEGER) AS height,
                       CAST({META}.format AS VARCHAR) AS format,
                       CAST({META}.device AS VARCHAR) AS device,
                       CAST({META}.source_type AS VARCHAR) AS source_type,
                       CAST(octet_length({source.image_sql}) AS BIGINT) AS size,
                       CAST(md5({source.image_sql}) AS VARCHAR) AS md5
                FROM (SELECT *, image_metadata({source.image_sql}) AS {META} FROM {BATCH})
                ORDER BY {ROW}
                """
                ).to_arrow_table(),
            )
            _ = con.unregister(BATCH)

            if schema is None:
                schema = table.schema.with_metadata(metadata(table, file, marker))
                writer = pq.ParquetWriter(
                    out_file,
                    schema,
                    compression="none",
                    use_dictionary=False,
                    write_page_index=True,
                    write_statistics=statistics_columns(schema),
                    data_page_size=1,
                    write_batch_size=1,
                )
            assert writer is not None
            writer.write_table(
                table.replace_schema_metadata(schema.metadata),
                row_group_size=row_group_size,
            )
            rows += table.num_rows
    finally:
        if writer is not None:
            writer.close()
    return rows


# A row group should hold about this many bytes, within MIN_ROWS..MAX_ROWS rows. Measured: 100 rows
# of 140 KB (beans) and 1000 rows of 2.4 KB (CIFAR-10) read a batch of 32 fastest; 5000 rows of 2.4 KB
# were 2.7 times slower.
ROW_GROUP_BYTES = 4 * 1024 * 1024
MIN_ROWS = 100
MAX_ROWS = 1000


def auto_row_group_size(file: str) -> int:
    """Choose the rows per row group from the average size of a row in file."""
    import pyarrow.parquet as pq

    md = pq.read_metadata(file)
    total = sum(md.row_group(i).total_byte_size for i in range(md.num_row_groups))
    average = max(1, total // max(1, md.num_rows))
    return min(MAX_ROWS, max(MIN_ROWS, ROW_GROUP_BYTES // average))


def statistics_columns(schema: pa.Schema) -> list[str]:
    """Name the columns whose min and max a page keeps: every column except binary ones.

    With one image per page, the min and max of an image column are the image itself, so the file
    holds each image three times. CIFAR-10 went from 120 MB to 369 MB.
    """
    import io

    import pyarrow.parquet as pq

    buffer = io.BytesIO()
    pq.write_table(schema.empty_table(), buffer)
    parquet = pq.read_metadata(io.BytesIO(buffer.getvalue())).schema
    columns = [parquet.column(i) for i in range(len(parquet))]
    return [
        column.path
        for column in columns
        if not (
            column.physical_type == "BYTE_ARRAY" and column.logical_type.type == "NONE"
        )
    ]


def metadata(
    table: pa.Table, file: str, marker: dict[str, object]
) -> dict[bytes, bytes]:
    """Keep the file's metadata, add new columns to the Hub's "features", mark the file.

    The datasets library reads "huggingface" for each column's type. A column it does
    not list is missing from load_dataset, so every new column is added there.
    """
    import pyarrow.parquet as pq

    kept: dict[bytes, bytes] = dict(pq.ParquetFile(file).schema_arrow.metadata or {})
    if b"huggingface" in kept:
        info = cast(
            dict[str, dict[str, dict[str, object]]], json.loads(kept[b"huggingface"])
        )
        features = info.setdefault("info", {}).setdefault("features", {})
        for field in cast("list[pa.Field[pa.DataType]]", list(table.schema)):
            kind = str(field.type)
            if field.name not in features and kind in DATASET_DTYPE:
                features[field.name] = {
                    "dtype": DATASET_DTYPE[kind],
                    "_type": "Value",
                }
        kept[b"huggingface"] = json.dumps(info).encode()
    kept[b"duckroom"] = json.dumps(marker).encode()
    return kept
