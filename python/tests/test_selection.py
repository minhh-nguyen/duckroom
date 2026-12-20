import pickle
from pathlib import Path
from typing import cast

import duckdb
import pytest

from duckroom.connection import connect
from duckroom.index import index
from duckroom.selection import Selection
from tests.conftest import OTHER, PHOTO, write

PET = (
    Path(__file__).parents[1] / "data/timm_oxford-iiit-pet/train-00000-of-00001.parquet"
)
CIFAR10 = (
    Path(__file__).parents[1] / "data/uoft-cs_cifar10/train-00000-of-00001.parquet"
)


@pytest.fixture
def images(tmp_path: Path) -> Selection:
    """An index of two splits: PHOTO is 16 px wide, OTHER 12 px, junk has no width."""
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1), (b"junk", 0)])
    write(tmp_path / "test.parquet", [(PHOTO, 1)])
    return index(tmp_path, classes=["a", "b"])


def test_index_selects_every_image(images: Selection) -> None:
    assert len(images) == 4
    assert images.ids == (0, 1, 2, 3)


def test_split_and_min_width(images: Selection) -> None:
    # Files sort as test, train: the test image is id 0, train has ids 1, 2, 3.
    assert images.filter(split="test").ids == (0,)
    assert images.filter(split="train", min_width=13).ids == (1,)


def test_an_image_without_a_width_does_not_pass_min_width(images: Selection) -> None:
    assert images.filter(min_width=1).ids == (0, 1, 2)


def test_two_filters_equal_one_and_the_original_is_unchanged(
    images: Selection,
) -> None:
    chained = images.filter(split="train").filter(min_width=13)
    assert chained.ids == images.filter(split="train", min_width=13).ids
    assert images.ids == (0, 1, 2, 3)


def test_label_by_name_and_by_number(images: Selection) -> None:
    assert images.filter(label="b").ids == images.filter(label=1).ids == (0, 2)


@pytest.mark.parametrize(
    ("label", "split", "message"),
    [
        ("z", None, "the classes are"),
        (5, None, "No class number"),
        (None, "val", "the splits are"),
    ],
)
def test_a_wrong_value_is_an_error_that_lists_the_valid_ones(
    images: Selection, label: str | int | None, split: str | None, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _ = images.filter(label=label, split=split)


def test_a_selection_survives_pickle(images: Selection) -> None:
    train = images.filter(split="train", min_width=1)
    data = pickle.dumps(train)
    restored = cast(Selection, pickle.loads(data))
    assert restored.ids == train.ids
    assert restored[1] == OTHER


def test_pet_split_and_min_width_match_the_sql_written_by_hand() -> None:
    if not PET.exists():
        pytest.skip(f"{PET} is not downloaded")
    train = index(PET).filter(split="train", min_width=256)
    con = connect()
    expected = con.execute(
        "SELECT file_row_number FROM read_parquet(?, file_row_number = true) "
        + "WHERE image_metadata(image.bytes).width >= 256 ORDER BY file_row_number",
        [str(PET)],
    ).fetchall()
    hand_written = tuple(int(row[0]) for row in expected)  # pyright: ignore[reportAny]
    assert train.ids == hand_written


def test_labels_follow_the_ids(images: Selection) -> None:
    assert images.labels == [1, 0, 1, 0]
    assert images.filter(split="train").labels == [0, 1, 0]


def test_an_image_is_read_by_its_position_in_the_selection(
    images: Selection,
) -> None:
    assert [images[i] for i in range(4)] == [PHOTO, PHOTO, OTHER, b"junk"]
    assert images[-1] == b"junk"
    assert images.filter(split="train")[1] == OTHER
    with pytest.raises(IndexError):
        _ = images[4]


def test_fetch_keeps_the_order_asked_for(images: Selection) -> None:
    assert images.fetch([2, 0, 2]) == [OTHER, PHOTO, OTHER]


def test_a_null_image_is_an_error(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(None, 0), (PHOTO, 1)])
    selection = index(tmp_path)
    assert selection[1] == PHOTO
    with pytest.raises(ValueError, match="NULL"):
        _ = selection[0]


def test_drop_duplicates_keeps_the_first_of_equal_images(images: Selection) -> None:
    # PHOTO is id 0 (test) and id 1 (train); the first stays.
    assert images.drop_duplicates().ids == (0, 2, 3)


def test_sample_is_repeatable_sorted_and_a_subset(images: Selection) -> None:
    first = images.sample(2, seed=1)
    assert first.ids == images.sample(2, seed=1).ids
    assert len(first) == 2
    assert list(first.ids) == sorted(first.ids)
    assert set(first.ids) <= set(images.ids)
    with pytest.raises(ValueError, match="Cannot sample"):
        _ = images.sample(5)


def test_where_takes_a_sql_condition(images: Selection) -> None:
    assert images.where("width > 13").ids == (0, 1)
    assert images.ids == (0, 1, 2, 3)


def test_the_package_exports_index() -> None:
    import duckroom

    assert duckroom.index is index
    assert not hasattr(duckroom, "open")


@pytest.mark.parametrize(
    ("source", "column"), [(PET, "image"), (CIFAR10, "img")], ids=["pet", "cifar10"]
)
def test_real_dataset_fetch_returns_the_original_bytes(
    source: Path, column: str
) -> None:
    if not source.exists():
        pytest.skip(f"{source} is not downloaded")
    selection = index(source)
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


def test_repr_does_not_print_every_id(images: Selection) -> None:
    assert repr(images) == "Selection(4 images)"


@pytest.mark.parametrize(
    ("format", "device", "column"),
    [("nope", None, "format"), (None, "nope", "device")],
)
def test_an_unknown_format_or_device_is_an_error_that_lists_the_valid_ones(
    images: Selection, format: str | None, device: str | None, column: str
) -> None:
    with pytest.raises(ValueError, match=f"No {column} 'nope'; the values are"):
        _ = images.filter(format=format, device=device)


def test_a_known_format_keeps_the_images_of_that_format(images: Selection) -> None:
    assert images.filter(format="jpeg").ids == (0, 1, 2)


def test_a_text_label_column_filters_by_its_values(tmp_path: Path) -> None:
    con = duckdb.connect()
    _ = con.execute(
        "COPY (SELECT {bytes: ?::BLOB, path: NULL} AS image, 'cat' AS label "
        + "UNION ALL SELECT {bytes: ?::BLOB, path: NULL}, 'dog') "
        + f"TO '{tmp_path / 'train.parquet'}' (FORMAT parquet)",
        [PHOTO, OTHER],
    )
    selection = index(tmp_path)
    assert selection.filter(label="dog").ids == (1,)
    with pytest.raises(
        ValueError, match=r"No label 'fox'; the values are \['cat', 'dog'\]"
    ):
        _ = selection.filter(label="fox")


@pytest.mark.parametrize("codec", ["uncompressed", "snappy", "zstd"])
def test_fetch_after_the_file_changed_is_an_error(tmp_path: Path, codec: str) -> None:
    file = tmp_path / "train.parquet"
    write(file, [(PHOTO, 0), (OTHER, 1)], f", COMPRESSION {codec}")
    old = index(tmp_path)
    write(file, [(OTHER, 1), (PHOTO, 0)], f", COMPRESSION {codec}")

    with pytest.raises(ValueError, match="changed"):
        _ = old[0]


def test_changing_the_labels_list_does_not_change_the_selection(
    images: Selection,
) -> None:
    images.labels.reverse()

    assert images.labels == [1, 0, 1, 0]


@pytest.mark.parametrize("codec", ["uncompressed", "snappy", "zstd"])
def test_fetch_after_the_file_changed_is_an_error(tmp_path: Path, codec: str) -> None:
    file = tmp_path / "train.parquet"
    write(file, [(PHOTO, 0), (OTHER, 1)], f", COMPRESSION {codec}")
    old = index(tmp_path)
    write(file, [(OTHER, 1), (PHOTO, 0)], f", COMPRESSION {codec}")

    with pytest.raises(ValueError, match="changed"):
        _ = old[0]


def test_changing_the_labels_list_does_not_change_the_selection(
    images: Selection,
) -> None:
    images.labels.reverse()

    assert images.labels == [1, 0, 1, 0]


@pytest.mark.parametrize("codec", ["uncompressed", "snappy", "zstd"])
def test_fetch_after_the_file_changed_is_an_error(tmp_path: Path, codec: str) -> None:
    file = tmp_path / "train.parquet"
    write(file, [(PHOTO, 0), (OTHER, 1)], f", COMPRESSION {codec}")
    old = index(tmp_path)
    write(file, [(OTHER, 1), (PHOTO, 0)], f", COMPRESSION {codec}")

    with pytest.raises(ValueError, match="changed"):
        _ = old[0]


def test_changing_the_labels_list_does_not_change_the_selection(
    images: Selection,
) -> None:
    images.labels.reverse()

    assert images.labels == [1, 0, 1, 0]


@pytest.mark.parametrize("codec", ["uncompressed", "snappy", "zstd"])
def test_fetch_after_the_file_changed_is_an_error(tmp_path: Path, codec: str) -> None:
    file = tmp_path / "train.parquet"
    write(file, [(PHOTO, 0), (OTHER, 1)], f", COMPRESSION {codec}")
    old = index(tmp_path)
    write(file, [(OTHER, 1), (PHOTO, 0)], f", COMPRESSION {codec}")

    with pytest.raises(ValueError, match="changed"):
        _ = old[0]


def test_changing_the_labels_list_does_not_change_the_selection(
    images: Selection,
) -> None:
    images.labels.reverse()

    assert images.labels == [1, 0, 1, 0]


@pytest.mark.parametrize("codec", ["uncompressed", "snappy", "zstd"])
def test_fetch_after_the_file_changed_is_an_error(tmp_path: Path, codec: str) -> None:
    file = tmp_path / "train.parquet"
    write(file, [(PHOTO, 0), (OTHER, 1)], f", COMPRESSION {codec}")
    old = index(tmp_path)
    write(file, [(OTHER, 1), (PHOTO, 0)], f", COMPRESSION {codec}")

    with pytest.raises(ValueError, match="changed"):
        _ = old[0]


def test_changing_the_labels_list_does_not_change_the_selection(
    images: Selection,
) -> None:
    images.labels.reverse()

    assert images.labels == [1, 0, 1, 0]
