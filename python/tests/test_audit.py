"""Run with DUCKROOM_EXTENSION set to the local build: see the README."""

from pathlib import Path

import duckdb
import pytest

import duckroom
from tests.conftest import (
    AI_CREATED,
    AI_EDITED,
    CUT_HEADER,
    HEIC_AI,
    HEIC_CAMERA,
    HEIC_CUT,
    HEIC_NO_SIZE,
    OTHER,
    PHOTO,
    WEBP,
    write,
)


@pytest.fixture
def dataset(tmp_path: Path) -> Path:
    """One train split in two files, and a test split that leaks one train image."""
    write(
        tmp_path / "train-00000-of-00002.parquet",
        [(PHOTO, 0), (PHOTO, 0), (OTHER, 1), (AI_CREATED, 1)],
    )
    write(
        tmp_path / "train-00001-of-00002.parquet",
        [(AI_EDITED, 1), (WEBP, 0), (CUT_HEADER, 0), (None, None)],
    )
    write(tmp_path / "test-00000-of-00001.parquet", [(PHOTO, 0), (PHOTO, 0)])
    return tmp_path


def test_counts_of_one_split(dataset: Path) -> None:
    report = duckroom.audit(dataset, split="train")
    assert report.rows == 8
    assert report.splits == {"train": 8}
    assert report.classes == {"0": 4, "1": 3, "NULL": 1}
    assert report.formats == {"NULL": 2, "jpeg": 6}
    assert report.duplicates == 1


def test_unreadable_images_are_counted_apart(dataset: Path) -> None:
    report = duckroom.audit(dataset, split="train")
    assert (report.missing_image, report.format_null, report.width_null) == (1, 1, 1)


def test_ai_created_and_edited_are_counted_apart(dataset: Path) -> None:
    report = duckroom.audit(dataset, split="train")
    assert (report.declared_ai_created, report.declared_ai_edited) == (1, 1)


def test_heic_is_a_format_and_not_counted_as_unreadable(tmp_path: Path) -> None:
    rows = [(HEIC_CAMERA, 0), (HEIC_AI, 1), (PHOTO, 0), (WEBP, 1), (None, None)]
    write(tmp_path / "train.parquet", rows)
    report = duckroom.audit(tmp_path)
    assert report.formats == {"NULL": 2, "heic": 2, "jpeg": 1}
    # Only the WebP is another format, and only the NULL row has no bytes.
    assert (report.missing_image, report.format_null, report.width_null) == (1, 1, 0)
    assert report.width == duckroom.Spread(8, 8, 16)
    assert (report.declared_ai_created, report.declared_ai_edited) == (1, 0)


def test_a_heic_without_a_readable_size_is_counted_in_width_null(
    tmp_path: Path,
) -> None:
    write(
        tmp_path / "train.parquet", [(HEIC_NO_SIZE, 0), (HEIC_CUT, 0), (HEIC_CAMERA, 0)]
    )
    report = duckroom.audit(tmp_path)
    assert report.formats == {"heic": 3}
    # A cut or incomplete HEIC is still a HEIC, so it is not a format_null.
    assert (report.missing_image, report.format_null, report.width_null) == (0, 0, 2)
    assert report.dimensions == 1


def test_leakage_counts_an_image_once_and_ignores_the_chosen_split(
    dataset: Path,
) -> None:
    assert duckroom.audit(dataset, split="train").leakage == {"test/train": 1}
    assert duckroom.audit(dataset).leakage == {"test/train": 1}


def test_duplicates_do_not_cross_splits(dataset: Path) -> None:
    assert duckroom.audit(dataset).duplicates == 2


def test_spread_and_cameras(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 0), (PHOTO, 0)])
    report = duckroom.audit(tmp_path)
    assert report.width == duckroom.Spread(12, 16, 16)
    assert report.dimensions == 2
    assert (report.with_camera, report.cameras) == (3, 2)


def test_only_unreadable_images(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(WEBP, 0)])
    report = duckroom.audit(tmp_path)
    assert report.width is None
    assert report.dimensions == 0
    assert "width=None" in str(report)


def test_class_names_come_from_the_file_or_the_caller(tmp_path: Path) -> None:
    features = '{"info": {"features": {"label": {"names": ["cat", "dog", "cow"]}}}}'
    write(
        tmp_path / "train.parquet",
        [(PHOTO, 0), (OTHER, 1), (OTHER, -1)],
        f", KV_METADATA {{huggingface: '{features}'}}",
    )
    assert duckroom.audit(tmp_path).classes == {"cat": 1, "dog": 1, "cow": 0, "-1": 1}
    named = duckroom.audit(tmp_path, classes=["a", "b"])
    assert named.classes == {"a": 1, "b": 1, "-1": 1}


def test_plain_blob_column_with_other_names(tmp_path: Path) -> None:
    con = duckdb.connect()
    _ = con.execute('CREATE TABLE t ("my img" BLOB, kind VARCHAR)')
    _ = con.execute("INSERT INTO t VALUES (?, 'cat')", [PHOTO])
    _ = con.execute(f"COPY t TO '{tmp_path / 'all.parquet'}' (FORMAT parquet)")
    con.close()
    report = duckroom.audit(tmp_path / "all.parquet", label="kind")
    assert report.classes == {"cat": 1}
    assert report.width == duckroom.Spread(16, 16, 16)


def test_helpful_errors(dataset: Path, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="the splits are"):
        _ = duckroom.audit(dataset, split="validation")
    with pytest.raises(ValueError, match="the columns are"):
        _ = duckroom.audit(dataset, label="labels")
    with pytest.raises(FileNotFoundError):
        _ = duckroom.audit(tmp_path / "nowhere")
