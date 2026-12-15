from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

import duckdb

from duckroom.connection import connect
from duckroom.source import Source, open_source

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
    row_group_size: int = 100,
) -> OptimizedDataset:
    """Rewrite a local parquet dataset so a query can fetch one image, not a row group.

    path is a folder of parquet files, a glob or one file. out is a folder that receives
    new files; the input is only read. split names the one split to write, and is
    required when path holds several of them. image, label and classes name the columns,
    when the ones found automatically are wrong.

    Every image keeps its bytes, and gains columns: id (sorted, unique over all the
    files written), width, height, format, size, md5, device and source_type. A query
    can then filter on those without reading an image, and fetch a batch with
    WHERE id IN (...).
    """
    con = connect()
    try:
        source = open_source(con, path, image, label, classes)
        clash = [name for name in METADATA_COLUMNS if name in source.columns]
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
    row_group_size: int,
) -> list[str]:
    """Write one file per input file, one batch at a time, to fit a large dataset."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    marker: dict[str, object] = {
        "version": VERSION,
        "optimized": True,
        "image": source.image_sql,
        "label": source.label,
        "classes": source.classes,
        "split": split,
    }
    os.makedirs(out, exist_ok=True)
    base = 0
    written: list[str] = []
    selected = [file for file, name in source.files.items() if name == split]
    for index, file in enumerate(selected):
        reader = pq.ParquetFile(file)
        out_file = os.path.join(out, f"part-{index:05d}.parquet")
        schema: pa.Schema | None = None
        writer: pq.ParquetWriter | None = None
        for batch in reader.iter_batches(batch_size=row_group_size):
            # __row: DuckDB does not promise the order of an Arrow scan. Without it the
            # ids are right but attached to the wrong images, and nothing says so.
            row_numbers = pa.array(list(range(len(batch))), type=pa.int64())
            batch = batch.append_column("__row", row_numbers)
            _ = con.register("b", batch)
            table = cast(
                "pa.Table",
                con.sql(
                    f"""
                WITH m AS (SELECT *, image_metadata({source.image_sql}) AS meta FROM b)
                SELECT CAST({base} + __row AS BIGINT) AS id, * EXCLUDE (__row, meta),
                       CAST(meta.width AS INTEGER) AS width,
                       CAST(meta.height AS INTEGER) AS height,
                       CAST(meta.format AS VARCHAR) AS format,
                       CAST(meta.device AS VARCHAR) AS device,
                       CAST(meta.source_type AS VARCHAR) AS source_type,
                       CAST(octet_length({source.image_sql}) AS BIGINT) AS size,
                       CAST(md5({source.image_sql}) AS VARCHAR) AS md5
                FROM m ORDER BY __row
                """
                ).to_arrow_table(),
            )
            _ = con.unregister("b")

            if schema is None:
                schema = table.schema.with_metadata(metadata(table, file, marker))
                writer = pq.ParquetWriter(
                    out_file,
                    schema,
                    compression="none",
                    use_dictionary=False,
                    write_page_index=True,
                    data_page_size=1,
                    write_batch_size=1,
                )
            assert writer is not None
            writer.write_table(
                table.replace_schema_metadata(schema.metadata),
                row_group_size=row_group_size,
            )
            base += table.num_rows
        if writer is not None:
            writer.close()
            written.append(out_file)
    return written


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
