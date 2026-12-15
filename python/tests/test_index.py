import json
from pathlib import Path

import duckdb
import pytest

from duckroom.index import index
from tests.conftest import OTHER, PHOTO, write


def test_ids_run_over_every_file_and_match_the_images(tmp_path: Path) -> None:
    first = tmp_path / "train-00000-of-00002.parquet"
    second = tmp_path / "train-00001-of-00002.parquet"
    write(first, [(PHOTO, 0), (OTHER, 1)])
    write(second, [(OTHER, 2)])
    out = tmp_path / "index.parquet"

    _ = index(tmp_path, out=out)

    con = duckdb.connect()
    rows = con.execute(
        f"SELECT id, file, label, md5, size FROM read_parquet('{out}') ORDER BY id"
    ).fetchall()
    assert [row[0] for row in rows] == [0, 1, 2]
    assert [row[1] for row in rows] == [0, 0, 1]
    assert [row[2] for row in rows] == [0, 1, 2]
    # The index keeps a checksum of each image, not the image itself.
    expected = con.execute(
        "SELECT md5(image.bytes), octet_length(image.bytes) FROM read_parquet(?) "
        + "ORDER BY file_row_number",
        [str(first)],
    ).fetchall()
    assert [(row[3], row[4]) for row in rows[:2]] == expected
    assert con.execute(f"SELECT count(*) FROM read_parquet('{out}')").fetchall() == [
        (3,)
    ]


@pytest.mark.parametrize("name", ["size", "meta"])
def test_a_label_named_like_an_index_column_is_an_error(
    tmp_path: Path, name: str
) -> None:
    con = duckdb.connect()
    _ = con.execute(
        f"COPY (SELECT {{bytes: ?::BLOB, path: NULL}} AS image, 0 AS {name}) "
        + f"TO '{tmp_path / 'train.parquet'}' (FORMAT parquet)",
        [PHOTO],
    )
    with pytest.raises(ValueError, match="clashes"):
        _ = index(tmp_path, out=tmp_path / "index.parquet", label=name)


def test_classes_are_kept_in_the_index(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    out = tmp_path / "index.parquet"

    _ = index(tmp_path, out=out, classes=["cat", "dog"])

    con = duckdb.connect()
    record = con.execute(
        "SELECT decode(value) FROM parquet_kv_metadata(?) WHERE decode(key) = 'duckroom_index'",
        [str(out)],
    ).fetchall()
    assert json.loads(str(record[0][0]))["classes"] == ["cat", "dog"]


def test_a_second_run_ignores_the_first_index_in_the_folder(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    _ = index(tmp_path, out=tmp_path / "first.parquet")

    _ = index(tmp_path, out=tmp_path / "second.parquet")

    con = duckdb.connect()
    count = con.execute(
        f"SELECT count(*) FROM read_parquet('{tmp_path / 'second.parquet'}')"
    ).fetchall()
    assert count == [(2,)]


def test_the_index_is_zstd_compressed(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    out = tmp_path / "index.parquet"

    _ = index(tmp_path, out=out)

    con = duckdb.connect()
    codecs = con.execute(
        "SELECT DISTINCT compression FROM parquet_metadata(?) WHERE path_in_schema <> ''",
        [str(out)],
    ).fetchall()
    assert codecs == [("ZSTD",)]


def test_an_existing_out_file_is_not_overwritten(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    out = tmp_path / "index.parquet"
    _ = out.write_bytes(b"keep me")
    with pytest.raises(FileExistsError):
        _ = index(tmp_path, out=out)
    assert out.read_bytes() == b"keep me"


PET = (
    Path(__file__).parents[1] / "data/timm_oxford-iiit-pet/train-00000-of-00001.parquet"
)
CIFAR10 = (
    Path(__file__).parents[1] / "data/uoft-cs_cifar10/train-00000-of-00001.parquet"
)


@pytest.mark.parametrize(
    ("source", "rows", "column"),
    [(PET, 3680, "image"), (CIFAR10, 50000, "img")],
    ids=["pet", "cifar10"],
)
def test_real_dataset_ids_are_0_to_n_and_md5_matches(
    tmp_path: Path, source: Path, rows: int, column: str
) -> None:
    if not source.exists():
        pytest.skip(f"{source} is not downloaded")
    out = tmp_path / "index.parquet"

    _ = index(source, out=out)

    con = duckdb.connect()
    stats = con.execute(
        "SELECT count(*), min(id), max(id), count(DISTINCT id) "
        + f"FROM read_parquet('{out}')"
    ).fetchall()
    assert stats == [(rows, 0, rows - 1, rows)]
    mismatches = con.execute(
        f"""SELECT count(*) FROM read_parquet('{out}') i
        JOIN (SELECT md5({column}.bytes) AS md5, file_row_number AS n
              FROM read_parquet('{source}', file_row_number = true)) o
        ON o.n = i.id WHERE o.md5 <> i.md5"""
    ).fetchall()
    assert mismatches == [(0,)]
