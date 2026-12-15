"""Open an index and choose images from it with plain Python."""

from __future__ import annotations

import builtins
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
import pyarrow as pa

from duckroom.index import INDEX_VERSION, file_record
from duckroom.pages import read_image
from duckroom.source import INDEX_KEY, quote

# Rows of the index whose id is in the selection: the first "?" is the index path.
IN_SELECTION = "id IN (SELECT unnest(?::BIGINT[]))"


@dataclass(frozen=True, repr=False)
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
    codecs: tuple[str, ...]  # compression of the images in each original file
    image_sql: str  # SQL expression for the image bytes in an original file

    def __repr__(self) -> str:
        return f"Selection({len(self.ids)} images of {self.path.name!r})"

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

    @cached_property
    def places(self) -> dict[str, pa.Int64Array]:
        """Return where each image left lies in its original file, in the same order as ids.

        Read from the index once, then kept on this selection. A NULL read_offset means that
        the image can only be read with its whole page.
        """
        con = duckdb.connect()
        try:
            table = con.sql(
                "SELECT read_offset, read_length, raw_length, skip, size "
                + f"FROM read_parquet(?) WHERE {IN_SELECTION} ORDER BY id",
                params=[str(self.path), list(self.ids)],
            ).to_arrow_table()
        finally:
            con.close()
        return {
            name: cast(pa.Int64Array, table.column(name).combine_chunks())
            for name in table.column_names
        }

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
            value = self.label_value(label)  # raises if there is no label column
            add(cast(str, self.label_column), "=", value)
        if min_width is not None:
            add("width", ">=", min_width)
        if min_height is not None:
            add("height", ">=", min_height)
        if min_size is not None:
            add("size", ">=", min_size)
        if format is not None:
            add("format", "=", self.known_value("format", format))
        if device is not None:
            add("device", "=", self.known_value("device", device))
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

        An image with a known place is read straight from its file. The others are read through
        DuckDB, which is correct but can scan much of the original file. Only they use con;
        without it a one-thread connection is opened and closed here.
        """
        ids = [self.id_at(position) for position in positions]
        # A negative position counts from the end.
        rows = {image: p % len(self) for image, p in zip(ids, positions, strict=True)}
        found = self.read_places(rows)
        missing = [image for image in rows if image not in found]
        if missing:
            found.update(self.read_with_duckdb(missing, con))
        for image in rows:
            if image not in found:
                raise ValueError(
                    f"Image {image} has no bytes: it is NULL in the original"
                )
        return [found[image] for image in ids]

    def read_places(self, rows: dict[int, int]) -> dict[int, bytes]:
        """Read the images whose place is known. rows maps an id to its row in places."""
        by_file: dict[int, list[tuple[int, int, int]]] = {}
        if not rows:
            return {}
        places = self.places
        for image, row in rows.items():
            offset = cast(int | None, places["read_offset"][row].as_py())
            if offset is not None:
                by_file.setdefault(self.file_of(image), []).append((offset, image, row))
        found: dict[int, bytes] = {}
        for number, reads in by_file.items():
            # Unbuffered: a buffer would read more than the image needs.
            with builtins.open(self.files[number], "rb", buffering=0) as file:
                for offset, image, row in sorted(reads):
                    length, raw_length, skip, size = (
                        cast(int, places[name][row].as_py())
                        for name in ("read_length", "raw_length", "skip", "size")
                    )
                    _ = file.seek(offset)
                    data = file.read(length)
                    if len(data) != length:
                        raise ValueError(
                            f"{self.files[number]!r} ends inside image {image}; "
                            + "write the index again"
                        )
                    found[image] = read_image(
                        data, self.codecs[number], raw_length, skip, size
                    )
        return found

    def read_with_duckdb(
        self, images: list[int], con: duckdb.DuckDBPyConnection | None
    ) -> dict[int, bytes]:
        """Read images by their row number; an image that is NULL is not in the result."""
        rows_by_file: dict[int, list[int]] = {}
        for image in images:
            number = self.file_of(image)
            rows_by_file.setdefault(number, []).append(image - self.bases[number])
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
                    if data is not None:
                        found[self.bases[number] + cast(int, row)] = cast(bytes, data)
        finally:
            if con is None:
                connection.close()
        return found

    def file_of(self, image: int) -> int:
        """Return the number of the original file that holds this id."""
        return bisect_right(self.bases, image) - 1

    def id_at(self, position: int) -> int:
        """Return the id at a position; a negative position counts from the end."""
        if not -len(self.ids) <= position < len(self.ids):
            raise IndexError(f"Position {position} is outside {len(self.ids)} images")
        return self.ids[position]

    def label_value(self, label: str | int) -> str | int:
        """Return what the label column holds for a class given by name or number.

        With class names the column holds numbers. Without them it holds either numbers
        or text, so the value must be one the column has.
        """
        if self.label_column is None:
            raise ValueError("This index has no label column")
        if self.classes is None:
            return self.known_value(self.label_column, label)
        if isinstance(label, int):
            if not 0 <= label < len(self.classes):
                raise ValueError(
                    f"No class number {label}; there are {len(self.classes)} classes"
                )
            return label
        if label not in self.classes:
            raise ValueError(
                f"No class {label!r}; the classes are {list(self.classes)}"
            )
        return self.classes.index(label)

    def known_value(self, column: str, value: str | int) -> str | int:
        """Return value if the index has it in this column, else raise and list the valid ones."""
        rows = self.query_index(
            f"SELECT DISTINCT {quote(column)} FROM read_parquet(?) "
            + f"WHERE {quote(column)} IS NOT NULL ORDER BY 1"
        )
        valid = [cast(str | int, row[0]) for row in rows]
        if value not in valid:
            raise ValueError(f"No {column} {value!r}; the values are {valid}")
        return value

    def narrow(self, conditions: list[str], params: list[object]) -> Selection:
        """Return the selection of the images that also meet every condition."""
        where = " AND ".join([IN_SELECTION, *conditions])
        rows = self.query(
            f"SELECT id FROM read_parquet(?) WHERE {where} ORDER BY id", params
        )
        return replace(self, ids=first_column(rows))

    def query(self, sql: str, params: list[object]) -> list[tuple[object, ...]]:
        """Run sql on the index. Its first two parameters are the index path and the ids."""
        return self.run(sql, [str(self.path), list(self.ids), *params])

    def query_index(self, sql: str) -> list[tuple[object, ...]]:
        """Run sql on the whole index, whatever the selection. Its one parameter is the path."""
        return self.run(sql, [str(self.path)])

    @staticmethod
    def run(sql: str, params: list[object]) -> list[tuple[object, ...]]:
        """Run sql on a connection that lives only for this call."""
        con = duckdb.connect()
        try:
            return con.execute(sql, params).fetchall()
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
        try:
            record = cast(dict[str, object], json.loads(text))
        except json.JSONDecodeError as error:
            raise damaged(index_path) from error
        if not isinstance(record, dict):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise damaged(index_path)
        if record.get("version") != INDEX_VERSION:
            raise ValueError(
                f"The index has version {record.get('version')!r}; this duckroom reads "
                + f"version {INDEX_VERSION}. Write the index again"
            )
        try:
            records = cast(list[dict[str, object]], record["files"])
            check_files(index_path.parent, records)
            selection_fields = (
                cast(str | None, record["label"]),
                cast(list[str] | None, record["classes"]),
                cast(str, record["image"]),
                tuple(cast(int, r["base"]) for r in records),
                tuple(str(r["codec"]) for r in records),
            )
        except (KeyError, TypeError) as error:
            raise damaged(index_path) from error
        ids = con.execute(
            "SELECT id FROM read_parquet(?) ORDER BY id", [str(index_path)]
        ).fetchall()
        splits = con.execute(
            "SELECT DISTINCT split FROM read_parquet(?) ORDER BY split",
            [str(index_path)],
        ).fetchall()
    finally:
        con.close()
    label, classes, image_sql, bases, codecs = selection_fields
    return Selection(
        index_path,
        tuple(int(row[0]) for row in ids),  # pyright: ignore[reportAny]
        label,
        None if classes is None else tuple(classes),
        tuple(str(row[0]) for row in splits),  # pyright: ignore[reportAny]
        tuple(os.path.normpath(index_path.parent / str(r["path"])) for r in records),
        bases,
        codecs,
        image_sql,
    )


def damaged(index_path: Path) -> ValueError:
    """Return the error for an index whose record is not what index() writes."""
    return ValueError(
        f"The record inside {str(index_path)!r} is damaged or incomplete; write the index again"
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
