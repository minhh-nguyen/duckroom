"""Run with DUCKROOM_EXTENSION set to the local build: see the README."""

import os
import sys
from datetime import datetime
from pathlib import Path

import duckdb
import pytest

import duckroom
from tests.conftest import DATA, OTHER, PHOTO

COLUMNS = [
    "filename",
    "size",
    "brand",
    "device",
    "lens",
    "taken_at",
    "taken_at_utc",
    "latitude",
    "longitude",
    "altitude",
    "width",
    "height",
    "orientation",
    "iso",
    "f_number",
    "exposure_time",
    "focal_length",
    "focal_length_35mm",
    "flash",
    "format",
    "software",
    "title",
    "author",
    "keywords",
    "has_c2pa",
    "source_type",
    "generator",
]


def test_one_file_gives_one_row_with_every_column() -> None:
    table = duckroom.read_exif(DATA / "a.jpg")
    assert table.column_names == COLUMNS
    assert table.num_rows == 1
    row = table.to_pylist()[0]
    assert row["size"] == len(PHOTO)
    assert (row["brand"], row["device"], row["format"]) == (
        "Apple",
        "iPhone 15",
        "jpeg",
    )
    assert (row["width"], row["height"]) == (16, 12)
    assert row["taken_at"] == datetime(2025, 7, 14, 9, 30)
    assert row["has_c2pa"] is False


def test_a_glob_gives_one_row_per_file() -> None:
    table = duckroom.read_exif(DATA / "*.jpg")
    names = sorted(str(name) for name in table.column("filename").to_pylist())
    assert names == [
        str(DATA / name) for name in ("a.jpg", "b.jpg", "c.jpg", "no_exif.jpg")
    ]
    assert set(table.column("format").to_pylist()) == {"jpeg"}


def test_a_png_has_its_size_and_no_camera() -> None:
    row = duckroom.read_exif(DATA / "d.png").to_pylist()[0]
    assert (row["format"], row["width"], row["height"]) == ("png", 16, 8)
    assert (row["brand"], row["device"]) == (None, None)


def test_a_file_that_is_not_an_image_gets_null_format(tmp_path: Path) -> None:
    _ = (tmp_path / "photo.jpg").write_text("not an image")
    row = duckroom.read_exif(tmp_path / "photo.jpg").to_pylist()[0]
    assert (row["format"], row["width"], row["has_c2pa"]) == (None, None, None)


def test_xmp_keywords_are_a_list() -> None:
    row = duckroom.read_exif(DATA / "metadata" / "tags_xmp.jpg").to_pylist()[0]
    assert row["keywords"] == ["lake", "sunset", "gia đình"]


def test_a_pattern_that_matches_nothing_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(duckdb.IOException, match="No files found"):
        _ = duckroom.read_exif(tmp_path / "*.jpg")


def test_a_second_call_for_the_same_pattern_uses_the_cache(tmp_path: Path) -> None:
    photo = tmp_path / "a.jpg"
    _ = photo.write_bytes(PHOTO)
    first = duckroom.read_exif(photo)

    assert duckroom.read_exif(tmp_path / "a.jpg") is first
    assert duckroom.read_exif(str(photo)) is first


def test_a_changed_file_is_read_again(tmp_path: Path) -> None:
    photo = tmp_path / "a.jpg"
    _ = photo.write_bytes(PHOTO)
    _ = duckroom.read_exif(photo)
    _ = photo.write_bytes(b"not an image")

    assert duckroom.read_exif(photo).column("format").to_pylist() == [None]


def test_an_added_file_is_in_the_next_table(tmp_path: Path) -> None:
    _ = (tmp_path / "a.jpg").write_bytes(PHOTO)
    assert duckroom.read_exif(tmp_path / "*.jpg").num_rows == 1
    _ = (tmp_path / "b.jpg").write_bytes(OTHER)

    assert duckroom.read_exif(tmp_path / "*.jpg").num_rows == 2


def test_the_filename_is_the_path_as_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(DATA)

    assert duckroom.read_exif("a.jpg").column("filename").to_pylist() == ["a.jpg"]


def test_a_relative_pattern_follows_the_working_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, photo in (("one", PHOTO), ("two", OTHER)):
        (tmp_path / name).mkdir()
        _ = (tmp_path / name / "a.jpg").write_bytes(photo)
    monkeypatch.chdir(tmp_path / "one")
    first = duckroom.read_exif("a.jpg")
    monkeypatch.chdir(tmp_path / "two")

    assert duckroom.read_exif("a.jpg").column("size").to_pylist() == [len(OTHER)]
    assert first.column("size").to_pylist() == [len(PHOTO)]


def test_different_patterns_are_cached_apart(tmp_path: Path) -> None:
    _ = (tmp_path / "a.jpg").write_bytes(PHOTO)
    single = duckroom.read_exif(tmp_path / "a.jpg")
    globbed = duckroom.read_exif(tmp_path / "*.jpg")
    assert globbed is not single
    assert (single.num_rows, globbed.num_rows) == (1, 1)


def test_a_failed_pattern_is_not_cached(tmp_path: Path) -> None:
    pattern = tmp_path / "*.jpg"
    with pytest.raises(duckdb.IOException, match="No files found"):
        _ = duckroom.read_exif(pattern)
    _ = (tmp_path / "a.jpg").write_bytes(PHOTO)
    assert duckroom.read_exif(pattern).num_rows == 1


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="chmod does not stop this user from reading a file",
)
def test_a_file_without_read_permission_does_not_fail_the_query(
    tmp_path: Path,
) -> None:
    _ = (tmp_path / "good.jpg").write_bytes(PHOTO)
    locked = tmp_path / "locked.jpg"
    _ = locked.write_bytes(PHOTO)
    locked.chmod(0)
    try:
        rows = duckroom.read_exif(tmp_path / "*.jpg").sort_by("filename").to_pylist()
    finally:
        locked.chmod(0o600)
    assert [(row["device"], row["format"]) for row in rows] == [
        ("iPhone 15", "jpeg"),
        (None, None),
    ]
    assert rows[1]["size"] is None
    assert rows[1]["has_c2pa"] is None


def test_a_missing_extension_says_how_to_get_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DUCKROOM_EXTENSION", raising=False)
    _ = (tmp_path / "a.jpg").write_bytes(PHOTO)
    # DuckDB looks for installed extensions in the home folder.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    with pytest.raises(RuntimeError, match="INSTALL duckroom FROM community") as error:
        _ = duckroom.read_exif(tmp_path / "a.jpg")
    assert f"for DuckDB {duckdb.__version__}" in str(error.value)
