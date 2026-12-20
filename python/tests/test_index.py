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

    selection = index(tmp_path)

    table = selection.table
    assert table.column("id").to_pylist() == [0, 1, 2]
    assert table.column("file").to_pylist() == [0, 0, 1]
    assert table.column("label").to_pylist() == [0, 1, 2]
    # The index keeps a checksum of each image, not the image itself.
    con = duckdb.connect()
    _ = con.register("idx", table)
    expected = con.execute(
        "SELECT md5(image.bytes), octet_length(image.bytes) FROM read_parquet(?) "
        + "ORDER BY file_row_number",
        [str(first)],
    ).fetchall()
    assert (
        con.execute("SELECT md5, size FROM idx ORDER BY id LIMIT 2").fetchall()
        == expected
    )
    assert table.num_rows == 3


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
        _ = index(tmp_path, label=name)


def test_classes_are_kept_in_the_index(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])

    selection = index(tmp_path, classes=["cat", "dog"])

    assert selection.classes == ("cat", "dog")


def test_index_does_not_write_any_file(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    before = sorted(tmp_path.iterdir())

    _ = index(tmp_path)

    assert sorted(tmp_path.iterdir()) == before


def test_a_second_call_for_the_same_path_uses_the_cache(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    first = index(tmp_path)

    assert index(tmp_path) is first
    assert index(str(tmp_path)) is first


def test_a_changed_file_is_indexed_again(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    first = index(tmp_path)
    write(tmp_path / "train.parquet", [(OTHER, 1)])

    second = index(tmp_path)

    assert second is not first
    assert second.labels == [1]
    assert second[0] == OTHER


def test_an_added_file_is_indexed_again(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    assert len(index(tmp_path)) == 1
    write(tmp_path / "test.parquet", [(OTHER, 1)])

    assert len(index(tmp_path)) == 2


def test_the_cache_keeps_different_options_apart(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    plain = index(tmp_path)
    named = index(tmp_path, classes=["cat"])

    assert named is not plain
    assert plain.classes is None
    assert named.classes == ("cat",)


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
    source: Path, rows: int, column: str
) -> None:
    if not source.exists():
        pytest.skip(f"{source} is not downloaded")

    selection = index(source)

    assert selection.ids == tuple(range(rows))
    con = duckdb.connect()
    _ = con.register("idx", selection.table)
    mismatches = con.execute(
        f"""SELECT count(*) FROM idx i
        JOIN (SELECT md5({column}.bytes) AS md5, file_row_number AS n
              FROM read_parquet('{source}', file_row_number = true)) o
        ON o.n = i.id WHERE o.md5 <> i.md5"""
    ).fetchall()
    assert mismatches == [(0,)]
