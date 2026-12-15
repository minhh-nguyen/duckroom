import pickle
from pathlib import Path
from typing import cast

import duckdb
import pytest

from duckroom.connection import connect
from duckroom.index import index
from duckroom.selection import Selection
from duckroom.selection import open as open_index
from tests.conftest import OTHER, PHOTO, write

PET = (
    Path(__file__).parents[1] / "data/timm_oxford-iiit-pet/train-00000-of-00001.parquet"
)
CIFAR10 = (
    Path(__file__).parents[1] / "data/uoft-cs_cifar10/train-00000-of-00001.parquet"
)


@pytest.fixture
def images(tmp_path: Path) -> Path:
    """An index of two splits: PHOTO is 16 px wide, OTHER 12 px, junk has no width."""
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1), (b"junk", 0)])
    write(tmp_path / "test.parquet", [(PHOTO, 1)])
    return index(tmp_path, out=tmp_path / "out" / "index.parquet", classes=["a", "b"])


def test_open_selects_every_image(images: Path) -> None:
    selection = open_index(images)
    assert len(selection) == 4
    assert selection.ids == (0, 1, 2, 3)


def test_split_and_min_width(images: Path) -> None:
    selection = open_index(images)
    # Files sort as test, train: the test image is id 0, train has ids 1, 2, 3.
    assert selection.filter(split="test").ids == (0,)
    assert selection.filter(split="train", min_width=13).ids == (1,)


def test_an_image_without_a_width_does_not_pass_min_width(images: Path) -> None:
    assert open_index(images).filter(min_width=1).ids == (0, 1, 2)


def test_two_filters_equal_one_and_the_original_is_unchanged(images: Path) -> None:
    selection = open_index(images)
    chained = selection.filter(split="train").filter(min_width=13)
    assert chained.ids == selection.filter(split="train", min_width=13).ids
    assert selection.ids == (0, 1, 2, 3)


def test_label_by_name_and_by_number(images: Path) -> None:
    selection = open_index(images)
    assert selection.filter(label="b").ids == selection.filter(label=1).ids == (0, 2)


@pytest.mark.parametrize(
    ("label", "split", "message"),
    [
        ("z", None, "the classes are"),
        (5, None, "No class number"),
        (None, "val", "the splits are"),
    ],
)
def test_a_wrong_value_is_an_error_that_lists_the_valid_ones(
    images: Path, label: str | int | None, split: str | None, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _ = open_index(images).filter(label=label, split=split)


def test_a_changed_original_file_is_an_error(images: Path) -> None:
    write(images.parent.parent / "train.parquet", [(OTHER, 0)])
    with pytest.raises(ValueError, match="changed"):
        _ = open_index(images)


def test_a_missing_original_file_is_an_error(images: Path) -> None:
    (images.parent.parent / "train.parquet").unlink()
    with pytest.raises(ValueError, match="missing"):
        _ = open_index(images)


def test_a_file_that_is_not_an_index_is_an_error(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    with pytest.raises(ValueError, match="not an index"):
        _ = open_index(tmp_path / "train.parquet")


def test_another_version_is_an_error(images: Path, tmp_path: Path) -> None:
    other = tmp_path / "other.parquet"
    con = duckdb.connect()
    _ = con.execute(
        f"COPY (SELECT * FROM read_parquet('{images}')) TO '{other}' "
        + "(FORMAT parquet, KV_METADATA {'duckroom_index': "
        + """'{"version": 99, "files": []}'})"""
    )
    with pytest.raises(ValueError, match="version"):
        _ = open_index(other)


@pytest.mark.parametrize(
    "record",
    [
        '{"version": 3}',
        '{"version": 3, "files": [{}]}',
        "not json",
        "[]",
        "null",
        '"x"',
    ],
)
def test_a_damaged_record_is_an_error(
    images: Path, tmp_path: Path, record: str
) -> None:
    other = tmp_path / "other.parquet"
    con = duckdb.connect()
    _ = con.execute(
        f"COPY (SELECT * FROM read_parquet('{images}')) TO '{other}' "
        + f"(FORMAT parquet, KV_METADATA {{'duckroom_index': '{record}'}})"
    )
    with pytest.raises(ValueError, match="damaged"):
        _ = open_index(other)


def test_a_selection_survives_pickle(images: Path) -> None:
    train = open_index(images).filter(split="train", min_width=1)
    data = pickle.dumps(train)
    restored = cast(Selection, pickle.loads(data))
    assert restored.ids == train.ids


def test_pet_split_and_min_width_match_the_sql_written_by_hand(tmp_path: Path) -> None:
    if not PET.exists():
        pytest.skip(f"{PET} is not downloaded")
    train = open_index(index(PET, out=tmp_path / "pet.parquet")).filter(
        split="train", min_width=256
    )
    con = connect()
    expected = con.execute(
        "SELECT file_row_number FROM read_parquet(?, file_row_number = true) "
        + "WHERE image_metadata(image.bytes).width >= 256 ORDER BY file_row_number",
        [str(PET)],
    ).fetchall()
    hand_written = tuple(int(row[0]) for row in expected)  # pyright: ignore[reportAny]
    assert train.ids == hand_written


def test_labels_follow_the_ids(images: Path) -> None:
    selection = open_index(images)
    assert selection.labels == [1, 0, 1, 0]
    assert selection.filter(split="train").labels == [0, 1, 0]


def test_an_image_is_read_by_its_position_in_the_selection(images: Path) -> None:
    selection = open_index(images)
    assert [selection[i] for i in range(4)] == [PHOTO, PHOTO, OTHER, b"junk"]
    assert selection[-1] == b"junk"
    assert selection.filter(split="train")[1] == OTHER
    with pytest.raises(IndexError):
        _ = selection[4]


def test_fetch_keeps_the_order_asked_for(images: Path) -> None:
    assert open_index(images).fetch([2, 0, 2]) == [OTHER, PHOTO, OTHER]


def test_a_null_image_is_an_error(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(None, 0), (PHOTO, 1)])
    selection = open_index(index(tmp_path, out=tmp_path / "idx" / "index.parquet"))
    assert selection[1] == PHOTO
    with pytest.raises(ValueError, match="NULL"):
        _ = selection[0]


def test_drop_duplicates_keeps_the_first_of_equal_images(images: Path) -> None:
    # PHOTO is id 0 (test) and id 1 (train); the first stays.
    assert open_index(images).drop_duplicates().ids == (0, 2, 3)


def test_sample_is_repeatable_sorted_and_a_subset(images: Path) -> None:
    selection = open_index(images)
    first = selection.sample(2, seed=1)
    assert first.ids == selection.sample(2, seed=1).ids
    assert len(first) == 2
    assert list(first.ids) == sorted(first.ids)
    assert set(first.ids) <= set(selection.ids)
    with pytest.raises(ValueError, match="Cannot sample"):
        _ = selection.sample(5)


def test_where_takes_a_sql_condition(images: Path) -> None:
    selection = open_index(images)
    assert selection.where("width > 13").ids == (0, 1)
    assert selection.ids == (0, 1, 2, 3)


def test_the_package_exports_index_and_open() -> None:
    import duckroom

    assert duckroom.index is index
    assert duckroom.open is open_index


@pytest.mark.parametrize(
    ("source", "column"), [(PET, "image"), (CIFAR10, "img")], ids=["pet", "cifar10"]
)
def test_real_dataset_fetch_returns_the_original_bytes(
    tmp_path: Path, source: Path, column: str
) -> None:
    if not source.exists():
        pytest.skip(f"{source} is not downloaded")
    selection = open_index(index(source, out=tmp_path / "index.parquet"))
    positions = [7, 0, 100]
    con = duckdb.connect()
    expected = {
        int(row[0]): row[1]  # pyright: ignore[reportAny]
        for row in con.execute(
            f"SELECT file_row_number, {column}.bytes "
            + "FROM read_parquet(?, file_row_number = true) "
            + "WHERE file_row_number IN (0, 7, 100)",
            [str(source)],
        ).fetchall()
    }
    assert selection.fetch(positions) == [expected[p] for p in positions]


def test_repr_does_not_print_every_id(images: Path) -> None:
    assert repr(open_index(images)) == "Selection(4 images of 'index.parquet')"


@pytest.mark.parametrize(
    ("format", "device", "column"),
    [("nope", None, "format"), (None, "nope", "device")],
)
def test_an_unknown_format_or_device_is_an_error_that_lists_the_valid_ones(
    images: Path, format: str | None, device: str | None, column: str
) -> None:
    with pytest.raises(ValueError, match=f"No {column} 'nope'; the values are"):
        _ = open_index(images).filter(format=format, device=device)


def test_a_known_format_keeps_the_images_of_that_format(images: Path) -> None:
    assert open_index(images).filter(format="jpeg").ids == (0, 1, 2)


def test_a_text_label_column_filters_by_its_values(tmp_path: Path) -> None:
    con = duckdb.connect()
    _ = con.execute(
        "COPY (SELECT {bytes: ?::BLOB, path: NULL} AS image, 'cat' AS label "
        + "UNION ALL SELECT {bytes: ?::BLOB, path: NULL}, 'dog') "
        + f"TO '{tmp_path / 'train.parquet'}' (FORMAT parquet)",
        [PHOTO, OTHER],
    )
    selection = open_index(index(tmp_path, out=tmp_path / "idx" / "index.parquet"))
    assert selection.filter(label="dog").ids == (1,)
    with pytest.raises(
        ValueError, match=r"No label 'fox'; the values are \['cat', 'dog'\]"
    ):
        _ = selection.filter(label="fox")
