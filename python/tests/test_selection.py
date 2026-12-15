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
