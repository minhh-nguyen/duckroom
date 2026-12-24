"""parquet_image_locations in C++ must find the same places as pages.locate in Python."""

import random
from pathlib import Path
from typing import Literal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from duckroom.connection import connect
from duckroom.pages import Location, locate


def blobs() -> list[bytes | None]:
    """Return values that are smaller and larger than a Snappy fragment, and some NULL or empty."""
    rng = random.Random(0)
    values: list[bytes | None] = [None, b"", b"a" * 200_000, rng.randbytes(150_000)]
    values += [rng.randbytes(rng.randrange(1, 5000)) for _ in range(400)]
    values += [b"abc" * rng.randrange(1, 3000) for _ in range(100)]
    # Equal values may get different places: Python keeps the last one, C++ the first
    return [*dict.fromkeys(values), None]


@pytest.mark.parametrize("compression", ["snappy", "none"])
@pytest.mark.parametrize("use_dictionary", [False, True])
@pytest.mark.parametrize("page_version", ["1.0", "2.0"])
def test_same_places_as_python(
    tmp_path: Path,
    compression: Literal["snappy", "none"],
    use_dictionary: bool,
    page_version: Literal["1.0", "2.0"],
) -> None:
    values = blobs()
    table = pa.table(
        {
            "image": pa.array(
                [None if v is None else {"bytes": v} for v in values],
                pa.struct([("bytes", pa.binary())]),
            )
        }
    )
    file = str(tmp_path / "data.parquet")
    pq.write_table(
        table,
        file,
        compression=compression,
        use_dictionary=use_dictionary,
        data_page_version=page_version,
        row_group_size=200,
        data_page_size=100_000,
    )
    con = connect()
    rows = con.execute(
        "SELECT md5, read_offset, read_length, raw_length, skip, size "
        + "FROM parquet_image_locations(?, 'image.bytes')",
        [file],
    ).fetchall()
    con.close()
    found = {str(row[0]): row[1:] for row in rows}
    _, expected = locate(file, "image.bytes")
    assert len(found) == len(rows)
    assert found.keys() == expected.keys()
    for digest, place in expected.items():
        # Python gives no size; the C++ row has it after the four fields of a Location
        assert found[digest][: len(Location._fields)] == tuple(place)


def test_damaged_column_name_is_an_ordinary_error(tmp_path: Path) -> None:
    file = tmp_path / "data.parquet"
    pq.write_table(pa.table({"content": [b"x"]}), file, store_schema=False)
    _ = file.write_bytes(file.read_bytes().replace(b"content", b"conten\x82"))
    con = connect()
    with pytest.raises(duckdb.InvalidInputException, match="no column"):
        _ = con.execute(
            "SELECT * FROM parquet_image_locations(?, 'content')", [str(file)]
        ).fetchall()
    con.close()


@pytest.mark.parametrize("compression", ["gzip", "brotli", "zstd", "lz4"])
def test_every_value_is_read_back(
    tmp_path: Path, compression: Literal["gzip", "brotli", "zstd", "lz4"]
) -> None:
    values = blobs()
    file = str(tmp_path / "data.parquet")
    pq.write_table(
        pa.table({"content": pa.array(values, pa.binary())}),
        file,
        compression=compression,
        use_dictionary=False,
        row_group_size=200,
        data_page_size=100_000,
    )
    con = connect()
    rows = con.execute(
        "SELECT md5, read_parquet_image(filename, codec, read_offset, read_length, "
        + "raw_length, skip, size) FROM parquet_image_locations(?, 'content')",
        [file],
    ).fetchall()
    con.close()
    expected = {value for value in values if value}
    assert {bytes(row[1]) for row in rows} - {
        b""
    } == expected  # pyright: ignore[reportAny]
