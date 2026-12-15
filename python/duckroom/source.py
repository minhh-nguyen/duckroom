"""Find the parquet files of a dataset, their splits, their columns and their class names."""

import glob
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass

import duckdb

# "train-00000-of-00003.parquet" and "train.parquet" both belong to the split "train".
SHARD_SUFFIX = re.compile(r"-\d+-of-\d+$")
LABEL_NAMES = ("label", "labels")
# Key in the metadata of an index written by duckroom.index(); such a file is not a dataset.
INDEX_KEY = "duckroom_index"


@dataclass(frozen=True)
class Source:
    """The parquet files of one dataset, and how to read an image and a label from them."""

    files: dict[str, str]  # file path -> split name
    image_sql: str  # SQL expression for the image bytes
    label: str | None  # label column, if there is one
    classes: list[str] | None  # class names, in the order of the integer labels
    columns: dict[str, str]  # column names, SQL type

    @property
    def image_path(self) -> str:
        """Return the path of the image bytes in the parquet schema, such as image.bytes."""
        name = self.image_sql.removesuffix(".bytes")
        field = self.image_sql[len(name) :]
        return name[1:-1].replace('""', '"') + field

    @property
    def splits(self) -> list[str]:
        """Return the split names, in the order of the files."""
        return list(dict.fromkeys(self.files.values()))


def quote(name: str) -> str:
    """Quote a column name for SQL."""
    return '"' + name.replace('"', '""') + '"'


def split_name(file: str) -> str:
    """Return the split a parquet file belongs to, read from its name."""
    return SHARD_SUFFIX.sub("", os.path.splitext(os.path.basename(file))[0])


def find_files(path: str | os.PathLike[str]) -> dict[str, str]:
    """Return the parquet files of a folder, a glob or a single file, with their split."""
    pattern: str = os.path.expanduser(os.fspath(path))
    if os.path.isdir(pattern):
        files = glob.glob(os.path.join(glob.escape(pattern), "*.parquet"))
    elif os.path.isfile(pattern):
        files = [pattern]
    else:
        files = glob.glob(pattern, recursive=True)
    if not files:
        raise FileNotFoundError(
            f"No parquet file found at {pattern!r} (local files only)"
        )
    return {os.path.abspath(file): split_name(file) for file in sorted(files)}


def find_image(columns: dict[str, str], image: str | None) -> str:
    """Return the SQL for the image bytes: a BLOB column, or the Hub's STRUCT(bytes, path)."""

    def is_image(column_type: str) -> bool:
        return column_type == "BLOB" or (
            column_type.startswith("STRUCT(") and "bytes BLOB" in column_type
        )

    if image is None:
        candidates = [name for name, kind in columns.items() if is_image(kind)]
        if len(candidates) != 1:
            raise ValueError(
                f"Found {len(candidates)} image columns {candidates}; pass image=..."
            )
        image = candidates[0]
    elif image not in columns:
        raise ValueError(f"No column {image!r}; the columns are {list(columns)}")
    elif not is_image(columns[image]):
        raise ValueError(f"Column {image!r} is {columns[image]}, not image bytes")
    return quote(image) + ("" if columns[image] == "BLOB" else ".bytes")


def find_label(columns: dict[str, str], label: str | None) -> str | None:
    """Return the label column: the one asked for, or a column named label or labels."""
    if label is not None:
        if label not in columns:
            raise ValueError(f"No column {label!r}; the columns are {list(columns)}")
        return label
    candidates = [name for name in LABEL_NAMES if name in columns]
    if len(candidates) > 1:
        raise ValueError(f"Found several label columns {candidates}; pass label=...")
    return candidates[0] if candidates else None


def read_classes(
    con: duckdb.DuckDBPyConnection, file: str, label: str
) -> list[str] | None:
    """Return the class names the Hub's datasets library stores inside a parquet file."""
    rows = con.execute(
        "SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'huggingface'",
        [file],
    ).fetchall()
    if not rows:
        return None
    try:
        names = json.loads(rows[0][0])["info"]["features"][label]["names"]  # pyright: ignore[reportAny]
    except (ValueError, KeyError, TypeError):
        return None  # not a ClassLabel column
    return [str(name) for name in names]  # pyright: ignore[reportAny]


def is_index(con: duckdb.DuckDBPyConnection, file: str) -> bool:
    """Return True if file is an index written by duckroom.index(), not a dataset."""
    rows = con.execute(
        "SELECT count(*) FROM parquet_kv_metadata(?) WHERE decode(key) = ?",
        [file, INDEX_KEY],
    ).fetchall()
    return int(rows[0][0]) > 0  # pyright: ignore[reportAny]


def open_source(
    con: duckdb.DuckDBPyConnection,
    path: str | os.PathLike[str],
    image: str | None = None,
    label: str | None = None,
    classes: Sequence[str] | None = None,
) -> Source:
    """Find the files and columns of a dataset; image, label and classes override the guess."""
    files = {
        file: split
        for file, split in find_files(path).items()
        if not is_index(con, file)
    }
    if not files:
        raise FileNotFoundError(f"Only index files at {path!r}; no data file")
    described = con.execute(
        "DESCRIBE SELECT * FROM read_parquet(?)", [list(files)]
    ).fetchall()
    columns = {str(row[0]): str(row[1]) for row in described}  # pyright: ignore[reportAny]
    label = find_label(columns, label)
    names = list(classes) if classes is not None else None
    if names is None and label is not None:
        names = read_classes(con, next(iter(files)), label)
    return Source(files, find_image(columns, image), label, names, columns)
