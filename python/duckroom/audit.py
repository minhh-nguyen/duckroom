"""Report what is in an image dataset, from the file headers only."""

import os
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import override

import duckdb

from duckroom.connection import connect
from duckroom.source import Source, open_source, quote


@dataclass(frozen=True)
class Spread:
    """Smallest, middle and largest value of a column; NULLs are left out."""

    min: int
    median: int
    max: int

    @override
    def __str__(self) -> str:
        return f"{self.min}..{self.max} (median {self.median})"


@dataclass(frozen=True)
class AuditReport:
    """What audit() found. Counts are rows, except leakage, which counts distinct images."""

    rows: int
    splits: dict[str, int]
    classes: dict[str, int]
    formats: dict[str, int]
    size: Spread | None  # bytes
    width: Spread | None  # pixels
    height: Spread | None  # pixels
    dimensions: int  # number of different width x height pairs
    missing_image: int  # no bytes stored in the row
    format_null: (
        int  # bytes that are not a JPEG, PNG or HEIC: another format, or not an image
    )
    width_null: int  # a JPEG, PNG or HEIC whose header has no readable size
    duplicates: int  # rows that repeat the exact bytes of another row in the same split
    leakage: dict[str, int]  # "train/test" -> images with the same bytes in both splits
    with_camera: int
    cameras: int  # number of different camera models
    declared_ai_created: int
    declared_ai_edited: int

    @override
    def __str__(self) -> str:
        return "\n".join(
            [
                f"rows={self.rows}  splits={self.splits}",
                f"classes={self.classes}",
                f"formats={self.formats}  dimensions={self.dimensions}",
                f"size={self.size} bytes",
                f"width={self.width}  height={self.height}",
                (
                    f"missing_image={self.missing_image}  format_null={self.format_null}  "
                    f"width_null={self.width_null}"
                ),
                f"duplicates={self.duplicates}  leakage={self.leakage}",
                f"with_camera={self.with_camera}  cameras={self.cameras}",
                (
                    f"declared_ai_created={self.declared_ai_created}  "
                    f"declared_ai_edited={self.declared_ai_edited}"
                ),
            ]
        )


def audit(
    path: str | os.PathLike[str],
    split: str | None = None,
    *,
    image: str | None = None,
    label: str | None = None,
    classes: Sequence[str] | None = None,
) -> AuditReport:
    """Report the content of a local parquet dataset without decoding any image.

    path is a folder of parquet files, a glob or one file. split limits the report to one split;
    leakage always compares every split, because a leak involves two of them. image and label name
    the columns, and classes the class names, when the ones found automatically are wrong.

    Only headers are read: an image cut off in the middle of its pixels still looks fine here.
    """
    con = connect()
    try:
        source = open_source(con, path, image, label, classes)
        if split is not None and split not in source.splits:
            raise ValueError(f"No split {split!r}; the splits are {source.splits}")
        scan(con, source)
        return build_report(con, source, split)
    finally:
        con.close()


def scan(con: duckdb.DuckDBPyConnection, source: Source) -> None:
    """Read every image once, and keep one small row of metadata for each in a table "images"."""
    _ = con.execute("CREATE TEMP TABLE files (file VARCHAR, split VARCHAR)")
    _ = con.executemany("INSERT INTO files VALUES (?, ?)", list(source.files.items()))
    label = "NULL" if source.label is None else quote(source.label)
    _ = con.execute(
        f"""
        CREATE TEMP TABLE images AS
        SELECT split, label, size, md5, meta.format, meta.width, meta.height, meta.device,
               meta.source_type
        FROM (
            SELECT filename AS file, CAST({label} AS VARCHAR) AS label,
                   octet_length({source.image_sql}) AS size, md5({source.image_sql}) AS md5,
                   image_metadata({source.image_sql}) AS meta
            FROM read_parquet(?)
        ) JOIN files USING (file)
        """,
        [list(source.files)],
    )


def build_report(
    con: duckdb.DuckDBPyConnection, source: Source, split: str | None
) -> AuditReport:
    """Summarize the table that scan() made."""
    _ = con.execute(
        "CREATE TEMP TABLE chosen AS SELECT * FROM images WHERE split = coalesce(?, split)",
        [split],
    )
    row = con.execute(
        """
        SELECT count(*),
               count(DISTINCT (width, height)) FILTER (width IS NOT NULL),
               count(*) FILTER (size IS NULL),
               count(*) FILTER (size IS NOT NULL AND format IS NULL),
               count(*) FILTER (format IS NOT NULL AND width IS NULL),
               count(md5) - count(DISTINCT (split, md5)) FILTER (md5 IS NOT NULL),
               count(device),
               count(DISTINCT device),
               -- IPTC writes trainedAlgorithmicMedia for an image made by AI, and
               -- compositeWithTrainedAlgorithmicMedia (capital T) for one edited with AI
               count(*) FILTER (source_type LIKE '%trainedAlgorithmicMedia'),
               count(*) FILTER (source_type LIKE '%compositeWithTrainedAlgorithmicMedia')
        FROM chosen
        """
    ).fetchall()[0]
    return AuditReport(
        rows=row[0],  # pyright: ignore[reportAny]
        splits=count_by(con, "split"),
        classes=(
            {}
            if source.label is None
            else name_classes(count_by(con, "label"), source.classes)
        ),
        formats=count_by(con, "format"),
        size=spread(con, "size"),
        width=spread(con, "width"),
        height=spread(con, "height"),
        dimensions=row[1],  # pyright: ignore[reportAny]
        missing_image=row[2],  # pyright: ignore[reportAny]
        format_null=row[3],  # pyright: ignore[reportAny]
        width_null=row[4],  # pyright: ignore[reportAny]
        duplicates=row[5],  # pyright: ignore[reportAny]
        leakage=count_leakage(con, source.splits),
        with_camera=row[6],  # pyright: ignore[reportAny]
        cameras=row[7],  # pyright: ignore[reportAny]
        declared_ai_created=row[8],  # pyright: ignore[reportAny]
        declared_ai_edited=row[9],  # pyright: ignore[reportAny]
    )


def count_by(con: duckdb.DuckDBPyConnection, column: str) -> dict[str, int]:
    """Count the chosen rows per value of a column; NULL is counted as "NULL"."""
    return dict(
        con.execute(
            f"SELECT coalesce({column}, 'NULL') AS value, count(*) FROM chosen "
            + "GROUP BY value ORDER BY try_cast(value AS BIGINT), value"
        ).fetchall()
    )


def name_classes(counts: dict[str, int], names: list[str] | None) -> dict[str, int]:
    """Replace integer labels by class names; show a class without any image as 0."""
    if names is None:
        return counts
    by_label = {str(index): name for index, name in enumerate(names)}
    named = dict.fromkeys(names, 0)
    for label, count in counts.items():
        name = by_label.get(label, label)
        named[name] = named.get(name, 0) + count
    return named


def spread(con: duckdb.DuckDBPyConnection, column: str) -> Spread | None:
    """Return the spread of a numeric column, or None when every value is NULL."""
    low, middle, high = con.execute(  # pyright: ignore[reportAny]
        f"SELECT min({column}), quantile_disc({column}, 0.5), max({column}) FROM chosen"
    ).fetchall()[0]
    return (
        None if low is None else Spread(low, middle, high)
    )  # pyright: ignore[reportAny]


def count_leakage(con: duckdb.DuckDBPyConnection, splits: list[str]) -> dict[str, int]:
    """Count the images whose exact bytes are in two splits, for every pair of splits."""
    found = {
        (first, second): count
        for first, second, count in con.execute(  # pyright: ignore[reportAny]
            """
            WITH hashes AS (SELECT DISTINCT split, md5 FROM images WHERE md5 IS NOT NULL)
            SELECT a.split, b.split, count(*)
            FROM hashes a JOIN hashes b ON a.md5 = b.md5 AND a.split <> b.split
            GROUP BY ALL
            """
        ).fetchall()
    }
    return {f"{a}/{b}": found.get((a, b), 0) for a, b in combinations(splits, 2)}
