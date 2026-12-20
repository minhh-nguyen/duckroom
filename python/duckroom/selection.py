"""Choose images from an in-memory index with plain Python."""

from __future__ import annotations

import builtins
import random
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import cast, override

import duckdb
import pyarrow as pa
import pyarrow.compute as pc

from duckroom.cache import file_stamp
from duckroom.pages import read_image
from duckroom.source import quote

# Name of the registered Arrow table when a query runs on the in-memory index.
INDEX_TABLE = "duckroom_index"
# Rows of the index whose id is in the selection: the only parameter is the list of ids.
IN_SELECTION = "id IN (SELECT unnest(?::BIGINT[]))"


@dataclass(frozen=True, repr=False)
class Selection:
    """The images of an in-memory index that are left after some filters.

    It keeps paths, numbers, strings and the Arrow table of the index, never a DuckDB
    connection, so it can be pickled and sent to the workers of a DataLoader.
    """

    table: pa.Table  # full index, one row per image, sorted by id
    ids: tuple[int, ...]  # ids in the original dataset, sorted
    label_column: str | None  # name of the label column in the index
    classes: tuple[str, ...] | None  # class names, in the order of the integer labels
    splits: tuple[str, ...]  # every split of the index, to check split=...
    files: tuple[str, ...]  # the original files, as absolute paths
    stamps: tuple[tuple[int, int], ...]  # size and time of each file when indexed
    bases: tuple[int, ...]  # the id of the first image of each original file
    codecs: tuple[str, ...]  # compression of the images in each original file
    image_sql: str  # SQL expression for the image bytes in an original file

    @override
    def __repr__(self) -> str:
        return f"Selection({len(self.ids)} images)"

    def __len__(self) -> int:
        return len(self.ids)

    def __getitem__(self, position: int) -> bytes:
        """Return the bytes of the image at this position in the selection."""
        return self.fetch([position])[0]

    @property
    def labels(self) -> list[int | None]:
        """Return the label of every image left, in the same order as ids.

        A new list each time, so changing it does not change this selection.
        """
        return list(self.stored_labels)

    @cached_property
    def stored_labels(self) -> tuple[int | None, ...]:
        """Read the labels from the index once, then keep them on this selection."""
        if self.label_column is None:
            raise ValueError("This index has no label column")
        rows = self.query(
            f"SELECT {quote(self.label_column)} FROM {INDEX_TABLE} "
            + f"WHERE {IN_SELECTION} ORDER BY id",
            [],
        )
        return tuple(cast(int | None, row[0]) for row in rows)

    @cached_property
    def places(self) -> dict[str, pa.Int64Array]:
        """Return where each image left lies in its original file, in the same order as ids.

        Read from the index once, then kept on this selection. A NULL read_offset means that
        the image can only be read with its whole page.
        """
        table = self.query_arrow(
            "SELECT read_offset, read_length, raw_length, skip, size "
            + f"FROM {INDEX_TABLE} WHERE {IN_SELECTION} ORDER BY id",
            [list(self.ids)],
        )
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
        min_height. label is a class name or a class number. Values are compared directly
        with the Arrow columns, never pasted into SQL text.
        """
        tests: list[pa.BooleanArray] = []

        def add(column: str, operator: str, value: str | int) -> None:
            data = self.table.column(column).combine_chunks()
            scalar = pa.scalar(value)
            test = (
                pc.equal(data, scalar)
                if operator == "="
                else pc.greater_equal(data, scalar)
            )
            tests.append(pc.fill_null(test, False))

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
        if not tests:
            return self
        mask = tests[0]
        for test in tests[1:]:
            mask = pc.and_(mask, test)
        if len(self.ids) != self.table.num_rows:
            membership = pc.is_in(
                self.table.column("id").combine_chunks(),
                value_set=pa.array(self.ids, type=pa.int64()),
            )
            mask = pc.and_(mask, membership)
        selected = pc.filter(
            self.table.column("id").combine_chunks(),
            mask,
        )
        return replace(self, ids=tuple(cast(list[int], selected.to_pylist())))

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
            + f"ORDER BY id) AS n FROM {INDEX_TABLE} WHERE {IN_SELECTION}) "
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
        without it a one-thread connection is opened and closed here. An original file that
        changed after it was indexed is an error.
        """
        ids = [self.id_at(position) for position in positions]
        self.check_unchanged(ids)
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

    def check_unchanged(self, images: Sequence[int]) -> None:
        """Raise if a file holding one of these images changed after it was indexed."""
        for number in {self.file_of(image) for image in images}:
            if file_stamp(self.files[number]) != self.stamps[number]:
                raise ValueError(
                    f"{self.files[number]!r} changed after it was indexed; "
                    + "call index() again"
                )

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
                        places[name][row].as_py()
                        for name in ("read_length", "raw_length", "skip", "size")
                    )
                    _ = file.seek(offset)
                    data = file.read(length)
                    if len(data) != length:
                        raise ValueError(
                            f"{self.files[number]!r} ends inside image {image}; "
                            + "the original file changed, call index() again"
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
            f"SELECT DISTINCT {quote(column)} FROM {INDEX_TABLE} "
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
            f"SELECT id FROM {INDEX_TABLE} WHERE {where} ORDER BY id", params
        )
        return replace(self, ids=first_column(rows))

    def query(self, sql: str, params: list[object]) -> list[tuple[object, ...]]:
        """Run sql on the index. Its first parameter is the list of ids."""
        return self.run(sql, [list(self.ids), *params])

    def query_index(self, sql: str) -> list[tuple[object, ...]]:
        """Run sql on the whole index, whatever the selection."""
        return self.run(sql, [])

    def query_arrow(self, sql: str, params: list[object]) -> pa.Table:
        """Run sql on the index and return an Arrow table."""
        con = duckdb.connect()
        try:
            _ = con.register(INDEX_TABLE, self.table)
            return cast(pa.Table, con.sql(sql, params=params).to_arrow_table())
        finally:
            con.close()

    def run(self, sql: str, params: list[object]) -> list[tuple[object, ...]]:
        """Run sql on a connection that lives only for this call."""
        con = duckdb.connect()
        try:
            _ = con.register(INDEX_TABLE, self.table)
            return con.execute(sql, params).fetchall()
        finally:
            con.close()


def first_column(rows: list[tuple[object, ...]]) -> tuple[int, ...]:
    """Return the first value of every row, the ids a query selected."""
    return tuple(cast(int, row[0]) for row in rows)
