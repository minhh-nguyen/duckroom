import hashlib
import random
from pathlib import Path
from typing import Literal

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from duckroom.connection import connect
from duckroom.index import index
from duckroom.pages import (
    Location,
    Page,
    UnknownLayoutError,
    fragment_starts,
    locate,
    locate_in_page,
    read_image,
)
from duckroom.selection import Selection

# Sizes around a 64 KiB fragment; text that repeats, so Snappy writes copies, and random bytes.
Compression = Literal["snappy", "none", "zstd", "gzip", "lz4"]
SIZES = (0, 1, 5000, 65531, 65532, 65536, 65537, 200_000)
RANDOM = random.Random(0)
IMAGES: list[bytes | None] = [
    *(RANDOM.randbytes(size) for size in SIZES),
    *((b"duckroom %d " % size * (size // 10 + 1))[:size] for size in SIZES[1:]),
    None,
    b"last",
]


def select(
    folder: Path,
    compression: Compression,
    nullable: bool = True,
    dictionary: bool = False,
    version: Literal["1.0", "2.0"] = "1.0",
) -> Selection:
    """Write IMAGES to a file with two row groups, and build its index."""
    images = IMAGES if nullable else [image for image in IMAGES if image is not None]
    schema = pa.schema([pa.field("image", pa.binary(), nullable=nullable)])
    table = pa.table({"image": pa.array(images, pa.binary())}, schema=schema)
    file = folder / "train.parquet"
    pq.write_table(
        table,
        file,
        compression=compression,
        use_dictionary=dictionary,
        row_group_size=9,
        data_page_version=version,
    )
    return index(file)


def no_duckdb(*_: object) -> dict[int, bytes]:
    raise AssertionError("read through DuckDB")


@pytest.mark.parametrize("version", ["1.0", "2.0"])
@pytest.mark.parametrize("compression", ["snappy", "none"])
@pytest.mark.parametrize("dictionary", [False, True])
@pytest.mark.parametrize("nullable", [False, True])
def test_images_are_read_without_duckdb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    compression: Compression,
    dictionary: bool,
    nullable: bool,
    version: Literal["1.0", "2.0"],
) -> None:
    selection = select(tmp_path, compression, nullable, dictionary, version)
    monkeypatch.setattr(Selection, "read_with_duckdb", no_duckdb)
    images = [image for image in IMAGES if image is not None]
    kept = selection.where("md5 IS NOT NULL")
    assert kept.fetch(range(len(kept))) == images
    assert kept[-1] == b"last"


@pytest.mark.parametrize("compression", ["zstd", "gzip", "lz4"])
def test_other_compressions_are_read_through_duckdb(
    tmp_path: Path, compression: Compression
) -> None:
    selection = select(tmp_path, compression)
    kept = selection.where("md5 IS NOT NULL")
    assert kept.places["read_offset"].null_count == len(kept)
    assert kept.fetch(range(len(kept))) == [i for i in IMAGES if i is not None]


def test_one_fetch_mixes_both_ways_and_keeps_the_order(tmp_path: Path) -> None:
    files: list[tuple[str, Compression]] = [("a", "snappy"), ("b", "zstd")]
    for name, compression in files:
        rows = pa.array([b"%s %d" % (name.encode(), i) for i in range(3)], pa.binary())
        table = pa.table({"image": rows})
        pq.write_table(table, tmp_path / f"{name}.parquet", compression=compression)
    selection = index(tmp_path)
    assert selection.fetch([4, 0, 5, 2, 4]) == [b"b 1", b"a 0", b"b 2", b"a 2", b"b 1"]


def test_an_empty_selection_has_no_places(tmp_path: Path) -> None:
    empty = select(tmp_path, "snappy").where("size < 0")
    assert len(empty.places["read_offset"]) == 0
    assert empty.fetch([]) == []


def write_images(
    folder: Path,
    images: list[bytes],
    version: Literal["1.0", "2.0"] | None,
    page_size: int = 1024 * 1024,
) -> Selection:
    """Write Snappy images; None leaves the page version to the pyarrow default."""
    file = folder / "train.parquet"
    table = pa.table({"image": pa.array(images, pa.binary())})
    if version is None:
        pq.write_table(table, file, compression="snappy", use_dictionary=False)
    else:
        pq.write_table(
            table,
            file,
            compression="snappy",
            use_dictionary=False,
            data_page_version=version,
            data_page_size=page_size,
            write_batch_size=1,  # the page size is checked after every batch of values
        )
    return index(file)


def test_the_default_page_version_of_pyarrow_is_read_without_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pyarrow 27 writes version 2 pages unless told otherwise, so this must not pin the version.
    images = [(b"duckroom %d " % i * 800)[:5000] for i in range(5)]
    selection = write_images(tmp_path, images, None)
    monkeypatch.setattr(Selection, "read_with_duckdb", no_duckdb)
    assert selection.places["read_offset"].null_count == 0
    assert selection.fetch([4, 0, 2]) == [images[4], images[0], images[2]]


def test_a_stored_version_2_page_in_a_snappy_file_is_read_without_duckdb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Random bytes do not compress, so the writer keeps the page as it is (is_compressed false).
    images = [RANDOM.randbytes(5000) for _ in range(5)]
    selection = write_images(tmp_path, images, "2.0")
    monkeypatch.setattr(Selection, "read_with_duckdb", no_duckdb)
    assert set(selection.places["codec"].to_pylist()) == {"UNCOMPRESSED"}
    assert selection.fetch([3, 0]) == [images[3], images[0]]


def test_one_snappy_file_can_hold_compressed_and_stored_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = [(b"duckroom %d " % i * 800)[:5000] for i in range(6)]
    images = [*text, *(RANDOM.randbytes(5000) for _ in range(6)), *text[:2]]
    selection = write_images(tmp_path, images, "2.0", page_size=12_000)
    monkeypatch.setattr(Selection, "read_with_duckdb", no_duckdb)
    assert set(selection.places["codec"].to_pylist()) == {"SNAPPY", "UNCOMPRESSED"}
    order = [11, 0, 7, 3, 9]
    assert selection.fetch(order) == [images[i] for i in order]


def test_a_fragment_that_needs_an_earlier_one_is_refused() -> None:
    raw = RANDOM.randbytes(65536)
    literal = bytes([61 << 2]) + (65535).to_bytes(2, "little") + raw
    copy = bytes([(4 - 1) << 2 | 2]) + (100).to_bytes(2, "little")  # 100 bytes back
    length = bytes([0x84, 0x80, 0x04])  # 65540 as a varint
    block = length + literal + copy
    assert pa.Codec("snappy").decompress(block, 65540, asbytes=True)[:65536] == raw
    assert fragment_starts(block, 65540) is None


def test_the_places_are_in_the_index_for_sql(tmp_path: Path) -> None:
    selection = select(tmp_path, "snappy")
    con = duckdb.connect()
    _ = con.register("idx", selection.table)
    rows = con.execute(
        "SELECT count(*), count(read_offset) FROM idx",
    ).fetchall()
    # Only the NULL image has no place.
    assert rows == [(len(IMAGES), len(IMAGES) - 1)]


@pytest.mark.parametrize(
    ("payload", "raw_size"),
    [(b"", 4), (b"\x05\x00\x00\x00x", 5)],
    ids=["truncated-payload", "value-longer-than-page"],
)
def test_a_truncated_or_invalid_page_payload_is_rejected(
    payload: bytes, raw_size: int
) -> None:
    found: dict[str, Location] = {}
    with pytest.raises(UnknownLayoutError):
        locate_in_page(
            payload,
            Page(0, len(payload), raw_size, levels=False, codec="UNCOMPRESSED"),
            found,
        )


def test_a_rejected_page_falls_back_to_duckdb_without_changing_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import duckroom.pages

    def reject_page(*_: object) -> None:
        raise UnknownLayoutError("test damaged page")

    monkeypatch.setattr(duckroom.pages, "locate_in_page", reject_page)
    selection = select(tmp_path, "snappy")
    kept = selection.where("md5 IS NOT NULL")

    assert kept.places["read_offset"].null_count == len(kept)
    assert kept.fetch(range(len(kept))) == [
        image for image in IMAGES if image is not None
    ]


def test_a_damaged_page_never_raises(tmp_path: Path) -> None:
    """Bytes damaged anywhere in the column give no places, so DuckDB reads it and reports the damage."""
    file = tmp_path / "train.parquet"
    blobs = [RANDOM.randbytes(5000), b"duckroom " * 3000, RANDOM.randbytes(70000)] * 8
    images = {hashlib.md5(blob).hexdigest(): blob for blob in blobs}
    table = pa.table({"image": pa.array(blobs, pa.binary())})
    pq.write_table(table, file, compression="snappy")
    good = file.read_bytes()
    chunk = pq.read_metadata(file).row_group(0).column(0)
    start = chunk.dictionary_page_offset or chunk.data_page_offset
    rng = random.Random(0)
    for _ in range(300):
        damaged = bytearray(good)
        for _ in range(rng.choice([1, 2, 4])):
            damaged[start + rng.randrange(chunk.total_compressed_size)] = rng.randrange(
                256
            )
        file.write_bytes(damaged)
        found = locate(str(file), "image")
        # A place for the md5 of a real image must give exactly that image.
        for digest, place in found.items():
            if digest in images:
                read = damaged[
                    place.read_offset : place.read_offset + place.read_length
                ]
                got = read_image(
                    bytes(read),
                    place.codec,
                    place.raw_length,
                    place.skip,
                    len(images[digest]),
                )
                assert hashlib.md5(got).hexdigest() == digest
                assert got == images[digest]


@pytest.mark.parametrize("compression", ["snappy", "none"])
@pytest.mark.parametrize("dictionary", [False, True])
def test_the_sql_function_reads_the_same_bytes(
    tmp_path: Path, compression: Compression, dictionary: bool
) -> None:
    file = tmp_path / "train.parquet"
    _ = select(tmp_path, compression, dictionary=dictionary)
    found = locate(str(file), "image")
    images = [image for image in IMAGES if image is not None]
    con = connect()
    try:
        for image in images:
            place = found[hashlib.md5(image).hexdigest()]
            rows = con.execute(
                "SELECT read_parquet_image(?, ?, ?, ?, ?, ?, ?)",
                [str(file), *place, len(image)],
            ).fetchall()
            assert rows == [(image,)], len(image)
    finally:
        con.close()
