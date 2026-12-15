"""Open an index and choose images from it with plain Python."""

from __future__ import annotations

import json
import os
import random
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import cast

import duckdb

from duckroom.index import INDEX_VERSION, file_record
from duckroom.source import INDEX_KEY, quote

# Rows of the index whose id is in the selection: the first "?" is the index path.
IN_SELECTION = "id IN (SELECT unnest(?::BIGINT[]))"


@dataclass(frozen=True)
class Selection:
    """The images of an index that are left after some filters.

    It keeps paths, numbers and strings, never a DuckDB connection, so it can be
    pickled and sent to the workers of a DataLoader.
    """

    path: Path  # the index file
    ids: tuple[int, ...]  # ids in the original dataset, sorted
    label_column: str | None  # name of the label column in the index
    classes: tuple[str, ...] | None  # class names, in the order of the integer labels
    splits: tuple[str, ...]  # every split of the index, to check split=...
    files: tuple[str, ...]  # the original files, as absolute paths
    bases: tuple[int, ...]  # the id of the first image of each original file
    image_sql: str  # SQL expression for the image bytes in an original file

    def __len__(self) -> int:
        return len(self.ids)

    def __getitem__(self, position: int) -> bytes:
        """Return the bytes of the image at this position in the selection."""
        return self.fetch([position])[0]

    @cached_property
    def labels(self) -> list[int | None]:
        """Return the label of every image left, in the same order as ids.

        Read from the index once, then kept on this selection.
        """
        if self.label_column is None:
            raise ValueError("This index has no label column")
        rows = self.query(
            f"SELECT {quote(self.label_column)} FROM read_parquet(?) "
            + f"WHERE {IN_SELECTION} ORDER BY id",
            [],
        )
        return [cast(int | None, row[0]) for row in rows]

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
        conditions: list[str] = []
        params: list[object] = []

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
        return self.narrow(conditions, params)

    def where(self, condition: str) -> Selection:
        """Keep the images for which a SQL condition on the index columns is true.

        The text goes into the query as it is, so never pass text from strangers.
        Use filter() for values that come from outside.
        """
        return self.narrow([f"({condition})"], [])

    def drop_duplicates(self) -> Selection:
        """Keep the first of several images with the same md5. An image without md5 stays."""
        rows = self.query(
            "SELECT id FROM (SELECT id, md5, row_number() OVER (PARTITION BY md5 "
            + f"ORDER BY id) AS n FROM read_parquet(?) WHERE {IN_SELECTION}) "
            + "WHERE n = 1 OR md5 IS NULL ORDER BY id",
            [],
        )
        return replace(self, ids=first_column(rows))

    def sample(self, n: int, seed: int = 0) -> Selection:
        """Choose n images at random, the same ones for the same seed; ids stay sorted."""
        if not 0 <= n <= len(self.ids):
            raise ValueError(f"Cannot sample {n} of {len(self.ids)} images")
        return replace(self, ids=tuple(sorted(random.Random(seed).sample(self.ids, n))))

    def fetch(
        self, positions: Sequence[int], con: duckdb.DuckDBPyConnection | None = None
    ) -> list[bytes]:
        """Return the bytes of the images at these positions, in this order.

        This reads through DuckDB: correct, but it can scan the whole original file.
        Pass con to reuse a connection; otherwise a one-thread connection is opened
        and closed here.
        """
        wanted = [self.id_at(position) for position in positions]
        rows_by_file: dict[int, list[int]] = {}
        for image_id in set(wanted):
            number = bisect_right(self.bases, image_id) - 1
            rows_by_file.setdefault(number, []).append(image_id - self.bases[number])
        found: dict[int, bytes] = {}
        # One thread: a DataLoader worker has its own process, and more threads here fight the
        # other workers for the same cores.
        connection = con
        if connection is None:
            connection = duckdb.connect(config={"threads": 1})
        try:
            for number, rows in rows_by_file.items():
                result = connection.execute(
                    f"SELECT file_row_number, {self.image_sql} "
                    + "FROM read_parquet(?, file_row_number = true) "
                    + "WHERE file_row_number IN (SELECT unnest(?::BIGINT[]))",
                    [self.files[number], rows],
                ).fetchall()
                for row, data in result:  # pyright: ignore[reportAny]
                    if data is not None:  # a NULL image is reported below
                        found[self.bases[number] + cast(int, row)] = cast(bytes, data)
        finally:
            if con is None:
                connection.close()
        images: list[bytes] = []
        for image_id in wanted:
            if image_id not in found:
                raise ValueError(
                    f"Image {image_id} has no bytes: it is NULL in the original"
                )
            images.append(found[image_id])
        return images

    def id_at(self, position: int) -> int:
        """Return the id at a position; a negative position counts from the end."""
        if not -len(self.ids) <= position < len(self.ids):
            raise IndexError(f"Position {position} is outside {len(self.ids)} images")
        return self.ids[position]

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

    def narrow(self, conditions: list[str], params: list[object]) -> Selection:
        """Return the selection of the images that also meet every condition."""
        where = " AND ".join([IN_SELECTION, *conditions])
        rows = self.query(
            f"SELECT id FROM read_parquet(?) WHERE {where} ORDER BY id", params
        )
        return replace(self, ids=first_column(rows))

    def query(self, sql: str, params: list[object]) -> list[tuple[object, ...]]:
        """Run sql on the index. Its first two parameters are the index path and the ids."""
        con = duckdb.connect()
        try:
            return con.execute(
                sql, [str(self.path), list(self.ids), *params]
            ).fetchall()
        finally:
            con.close()


def first_column(rows: list[tuple[object, ...]]) -> tuple[int, ...]:
    """Return the first value of every row, the ids a query selected."""
    return tuple(cast(int, row[0]) for row in rows)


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
        records = cast(list[dict[str, object]], record["files"])
        check_files(index_path.parent, records)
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
        tuple(os.path.normpath(index_path.parent / str(r["path"])) for r in records),
        tuple(cast(int, r["base"]) for r in records),
        cast(str, record["image"]),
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
