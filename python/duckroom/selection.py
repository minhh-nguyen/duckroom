"""Open an index and choose images from it with plain Python, without reading image bytes."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import duckdb

from duckroom.index import INDEX_VERSION, file_record
from duckroom.source import INDEX_KEY, quote


@dataclass(frozen=True)
class Selection:
    """The images of an index that are left after some filters.

    It keeps the path of the index and the ids, never a DuckDB connection, so it can be
    pickled and sent to the workers of a DataLoader.
    """

    path: Path
    ids: tuple[int, ...]  # ids in the original dataset, sorted
    label_column: str | None  # name of the label column in the index
    classes: tuple[str, ...] | None  # class names, in the order of the integer labels
    splits: tuple[str, ...]  # every split of the index, to check split=...

    def __len__(self) -> int:
        return len(self.ids)

    def filter(
        self,
        *,
        split: str | None = None,
        label: str | int | None = None,
        min_width: int | None = None,
        min_height: int | None = None,
        min_size: int | None = None,
        format: str | None = None,
        device: str | None = None,
    ) -> Selection:
        """Return a new Selection of the images that meet every given condition.

        An image whose width or height could not be read does not pass min_width or
        min_height. label is a class name or a class number. Values go to DuckDB as
        parameters, never into the SQL text.
        """
        conditions = ["id IN (SELECT unnest(?::BIGINT[]))"]
        params: list[object] = [list(self.ids)]

        def add(column: str, operator: str, value: object) -> None:
            conditions.append(f"{quote(column)} {operator} ?")
            params.append(value)

        if split is not None:
            if split not in self.splits:
                raise ValueError(
                    f"No split {split!r}; the splits are {list(self.splits)}"
                )
            add("split", "=", split)
        if label is not None:
            number = self.label_number(label)  # raises if there is no label column
            add(cast(str, self.label_column), "=", number)
        if min_width is not None:
            add("width", ">=", min_width)
        if min_height is not None:
            add("height", ">=", min_height)
        if min_size is not None:
            add("size", ">=", min_size)
        if format is not None:
            add("format", "=", format)
        if device is not None:
            add("device", "=", device)

        con = duckdb.connect()
        try:
            rows = con.execute(
                f"SELECT id FROM read_parquet(?) WHERE {' AND '.join(conditions)} ORDER BY id",
                [str(self.path), *params],
            ).fetchall()
        finally:
            con.close()
        ids = tuple(int(row[0]) for row in rows)  # pyright: ignore[reportAny]
        return Selection(self.path, ids, self.label_column, self.classes, self.splits)

    def label_number(self, label: str | int) -> int:
        """Return the number of a class given by its name or its number."""
        if self.label_column is None:
            raise ValueError("This index has no label column")
        if isinstance(label, int):
            if self.classes is not None and not 0 <= label < len(self.classes):
                raise ValueError(
                    f"No class number {label}; there are {len(self.classes)} classes"
                )
            return label
        if self.classes is None:
            raise ValueError(
                f"This index has no class names, so pass the number, not {label!r}"
            )
        if label not in self.classes:
            raise ValueError(
                f"No class {label!r}; the classes are {list(self.classes)}"
            )
        return self.classes.index(label)


def open(path: str | os.PathLike[str]) -> Selection:
    """Open an index written by index() and select all of its images.

    Stops with an error if the file is not an index, has another version, or if an
    original file is missing or changed since the index was written.
    """
    index_path = Path(os.path.abspath(os.fspath(path)))
    if not index_path.is_file():
        raise FileNotFoundError(f"No index file at {str(index_path)!r}")
    con = duckdb.connect()
    try:
        found = con.execute(
            "SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = ?",
            [str(index_path), INDEX_KEY],
        ).fetchall()
        if not found:
            raise ValueError(
                f"{str(index_path)!r} is not an index written by duckroom.index()"
            )
        text = str(found[0][0])  # pyright: ignore[reportAny]
        record = cast(dict[str, object], json.loads(text))
        if record.get("version") != INDEX_VERSION:
            raise ValueError(
                f"The index has version {record.get('version')!r}; this duckroom reads "
                + f"version {INDEX_VERSION}. Write the index again"
            )
        check_files(index_path.parent, cast(list[dict[str, object]], record["files"]))
        ids = con.execute(
            "SELECT id FROM read_parquet(?) ORDER BY id", [str(index_path)]
        ).fetchall()
        splits = con.execute(
            "SELECT DISTINCT split FROM read_parquet(?) ORDER BY split",
            [str(index_path)],
        ).fetchall()
    finally:
        con.close()
    classes = cast(list[str] | None, record["classes"])
    return Selection(
        index_path,
        tuple(int(row[0]) for row in ids),  # pyright: ignore[reportAny]
        cast(str | None, record["label"]),
        None if classes is None else tuple(classes),
        tuple(str(row[0]) for row in splits),  # pyright: ignore[reportAny]
    )


def check_files(folder: Path, records: list[dict[str, object]]) -> None:
    """Raise if an original file named by the index is missing or no longer the same."""
    for record in records:
        relative = str(record["path"])
        file = os.path.normpath(folder / relative)
        if not os.path.isfile(file):
            raise ValueError(f"The original file {relative!r} is missing: {file!r}")
        now = file_record(file, folder)
        if (now["size"], now["footer_sha256"]) != (
            record["size"],
            record["footer_sha256"],
        ):
            raise ValueError(
                f"The original file {relative!r} changed after the index was written; "
                + "write the index again"
            )
