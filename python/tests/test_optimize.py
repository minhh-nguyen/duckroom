"""Run with DUCKROOM_EXTENSION set to the local build: see the README."""

import json
import os
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from duckroom import audit
from duckroom.optimize import auto_row_group_size, optimize
from tests.conftest import CUT_HEADER, OTHER, PHOTO, WEBP, write


def q(sql: str, *params: object) -> list[tuple[object, ...]]:
    """Run one query on a fresh connection."""
    with duckdb.connect() as con:
        return con.execute(sql, params).fetchall()


def test_every_image_keeps_its_bytes(tmp_path: Path) -> None:
    write(
        tmp_path / "train.parquet",
        [(PHOTO, 0), (OTHER, 1), (CUT_HEADER, 0), (None, None)],
    )
    result = optimize(tmp_path, out=tmp_path / "out")
    before = q(
        "SELECT md5(image.bytes), label FROM read_parquet(?, file_row_number = true) "
        + "ORDER BY file_row_number",
        str(tmp_path / "train.parquet"),
    )
    after = q(
        "SELECT md5(image.bytes), label FROM read_parquet(?) ORDER BY id",
        result.files,
    )
    assert after == before


def test_id_is_unique_and_sorted_across_files(tmp_path: Path) -> None:
    write(
        tmp_path / "train-00000-of-00002.parquet",
        [(PHOTO, 0), (PHOTO, 0), (OTHER, 1)],
    )
    write(tmp_path / "train-00001-of-00002.parquet", [(CUT_HEADER, 1), (None, None)])
    result = optimize(tmp_path, out=tmp_path / "out")
    assert len(result.files) == 2
    # Read in file order, without ORDER BY: the page index only helps when ids are sorted there.
    ids = [
        value
        for file in result.files
        for value in pq.read_table(file)["id"].to_pylist()
    ]
    assert ids == list(range(5))


def test_page_index_exists_and_the_image_column_is_uncompressed(
    tmp_path: Path,
) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1), (CUT_HEADER, 0)])
    result = optimize(tmp_path, out=tmp_path / "out")
    md = pq.ParquetFile(result.files[0]).metadata
    paths = [md.schema.column(i).path for i in range(len(md.schema.names))]
    column = md.row_group(0).column(paths.index("image.bytes"))
    assert column.compression == "UNCOMPRESSED"
    assert column.has_offset_index
    assert md.num_row_groups == 1


def test_null_and_broken_images_are_kept(tmp_path: Path) -> None:
    write(
        tmp_path / "train.parquet",
        [(PHOTO, 0), (None, None), (WEBP, 1), (CUT_HEADER, 0)],
    )
    result = optimize(tmp_path, out=tmp_path / "out")
    counts = q(
        "SELECT count(*), count(image.bytes), count(width), count(md5) FROM read_parquet(?)",
        result.files,
    )[0]
    assert counts == (4, 3, 1, 3)


def test_huggingface_metadata_keeps_the_classes_and_lists_the_new_columns(
    tmp_path: Path,
) -> None:
    features = json.dumps(
        {
            "info": {
                "features": {"label": {"_type": "ClassLabel", "names": ["cat", "dog"]}}
            }
        }
    )
    write(
        tmp_path / "train.parquet",
        [(PHOTO, 0), (OTHER, 1)],
        f", KV_METADATA {{huggingface: '{features}'}}",
    )
    result = optimize(tmp_path, out=tmp_path / "out")
    assert result.classes == ["cat", "dog"]
    kept = pq.ParquetFile(result.files[0]).schema_arrow.metadata
    assert kept is not None
    written = json.loads(kept[b"huggingface"])["info"][
        "features"
    ]  # pyright: ignore[reportAny]
    assert written["label"] == {"_type": "ClassLabel", "names": ["cat", "dog"]}
    assert {name: written[name]["dtype"] for name in written if name != "label"} == {
        "id": "int64",
        "width": "int32",
        "height": "int32",
        "format": "string",
        "size": "int64",
        "md5": "string",
        "device": "string",
        "source_type": "string",
    }


def test_filter_by_id_returns_the_right_image_and_label(tmp_path: Path) -> None:
    write(
        tmp_path / "train-00000-of-00002.parquet",
        [(PHOTO, 0), (OTHER, 1)],
    )
    write(tmp_path / "train-00001-of-00002.parquet", [(CUT_HEADER, 1)])
    result = optimize(tmp_path, out=tmp_path / "out")
    assert q(
        "SELECT label, image.bytes FROM read_parquet(?) WHERE id = 1", result.files
    ) == [(1, OTHER)]


def test_split_is_required_when_there_are_several(tmp_path: Path) -> None:
    write(tmp_path / "train-00000-of-00001.parquet", [(PHOTO, 0)])
    write(tmp_path / "test-00000-of-00001.parquet", [(OTHER, 1)])
    with pytest.raises(ValueError, match="Several splits"):
        _ = optimize(tmp_path, out=tmp_path / "out")
    with pytest.raises(ValueError, match="No split"):
        _ = optimize(tmp_path, split="validation", out=tmp_path / "out")
    result = optimize(tmp_path, split="test", out=tmp_path / "out")
    assert result.split == "test"
    assert q("SELECT label, image.bytes FROM read_parquet(?)", result.files) == [
        (1, OTHER)
    ]


def test_out_folder_is_created(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0)])
    out = tmp_path / "deep" / "nested"
    result = optimize(tmp_path, out=out)
    assert out.is_dir()
    assert result.files == [str(out / "train-00000-of-00001.parquet")]


@pytest.mark.parametrize("name", ["id", "ID", "Width"])
def test_a_column_name_the_output_needs_is_an_error(tmp_path: Path, name: str) -> None:
    with duckdb.connect() as con:
        _ = con.execute(f"CREATE TABLE t (image BLOB, {name} BIGINT)")
        _ = con.execute("INSERT INTO t VALUES (?, 1)", [PHOTO])
        _ = con.execute(f"COPY t TO '{tmp_path / 'all.parquet'}' (FORMAT parquet)")
    with pytest.raises(ValueError, match="already has the columns"):
        _ = optimize(tmp_path, out=tmp_path / "out")


def test_a_first_batch_without_metadata_keeps_device_a_string(
    tmp_path: Path,
) -> None:
    # 100 rows without EXIF fill the first batch; the 50 with a camera follow.
    write(tmp_path / "train.parquet", [(CUT_HEADER, 0)] * 100 + [(PHOTO, 0)] * 50)
    result = optimize(tmp_path, out=tmp_path / "out")
    schema = pq.ParquetFile(result.files[0]).schema_arrow
    assert (
        schema.field("device").type == pa.string()
    )  # pyright: ignore[reportUnknownMemberType]
    assert q("SELECT count(*), count(device) FROM read_parquet(?)", result.files) == [
        (150, 50)
    ]


def test_every_image_has_its_own_page(tmp_path: Path) -> None:
    # Larger than 4 KB, so that no copy ends up in the column statistics.
    images = [PHOTO + bytes([n]) * 5000 for n in range(4)]
    write(tmp_path / "train.parquet", [(image, 0) for image in images])
    result = optimize(tmp_path, out=tmp_path / "out")
    raw = Path(result.files[0]).read_bytes()
    assert [raw.count(image) for image in images] == [1, 1, 1, 1]
    starts = [raw.index(image) for image in images]
    # Inside one page only a 4-byte length separates two values; a new page adds its header.
    gaps = [
        after - before - len(image)
        for before, after, image in zip(starts, starts[1:], images, strict=False)
    ]
    assert min(gaps) > 4


def test_metadata_belongs_to_the_image_in_the_same_row(tmp_path: Path) -> None:
    rows = [(PHOTO, 0), (OTHER, 1), (CUT_HEADER, 0), (OTHER, 1), (PHOTO, 0)]
    write(tmp_path / "train.parquet", rows)
    result = optimize(tmp_path, out=tmp_path / "out", row_group_size=2)
    found = q(
        "SELECT image.bytes, width, size, md5 = md5(image.bytes) FROM read_parquet(?) "
        + "ORDER BY id",
        result.files,
    )
    widths = {PHOTO: 16, OTHER: 12, CUT_HEADER: None}
    assert found == [(image, widths[image], len(image), True) for image, _ in rows]


def test_splits_can_share_one_out_folder(tmp_path: Path) -> None:
    write(tmp_path / "train-00000-of-00002.parquet", [(PHOTO, 0)])
    write(tmp_path / "train-00001-of-00002.parquet", [(PHOTO, 0)])
    write(tmp_path / "test-00000-of-00001.parquet", [(OTHER, 1)])
    out = tmp_path / "out"
    _ = optimize(tmp_path, split="train", out=out)
    _ = optimize(tmp_path, split="test", out=out)
    assert audit(out).splits == {"test": 1, "train": 2}


def test_an_existing_split_is_never_overwritten(tmp_path: Path) -> None:
    source = tmp_path / "train.parquet"
    write(source, [(PHOTO, 0)])
    before = source.read_bytes()
    with pytest.raises(FileExistsError, match="already has files"):
        _ = optimize(tmp_path, out=tmp_path)  # out is the input folder
    assert source.read_bytes() == before

    result = optimize(tmp_path, out=tmp_path / "out")
    first = Path(result.files[0]).read_bytes()
    with pytest.raises(FileExistsError, match="already has files"):
        _ = optimize(tmp_path, out=tmp_path / "out")
    assert Path(result.files[0]).read_bytes() == first


def test_an_error_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(tmp_path / "train-00000-of-00002.parquet", [(PHOTO, 0)])
    write(tmp_path / "train-00001-of-00002.parquet", [(OTHER, 1)] * 2)
    write_table = pq.ParquetWriter.write_table
    calls = 0

    def fail_on_the_last_batch(
        self: pq.ParquetWriter, table: pa.Table, row_group_size: int
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError("disk full")
        write_table(self, table, row_group_size)

    monkeypatch.setattr(pq.ParquetWriter, "write_table", fail_on_the_last_batch)
    with pytest.raises(OSError, match="disk full"):
        _ = optimize(tmp_path, out=tmp_path / "out", row_group_size=1)
    assert list((tmp_path / "out").iterdir()) == []


def test_an_empty_shard_leaves_no_gap(tmp_path: Path) -> None:
    write(tmp_path / "train-00000-of-00002.parquet", [])
    write(tmp_path / "train-00001-of-00002.parquet", [(PHOTO, 0)])
    result = optimize(tmp_path, out=tmp_path / "out")
    assert [Path(file).name for file in result.files] == [
        "train-00000-of-00001.parquet"
    ]


def test_columns_named_like_old_internal_names_are_kept(tmp_path: Path) -> None:
    with duckdb.connect() as con:
        _ = con.execute("CREATE TABLE t (image BLOB, meta VARCHAR, __row BIGINT)")
        _ = con.execute("INSERT INTO t VALUES (?, 'mine', 7)", [PHOTO])
        _ = con.execute(f"COPY t TO '{tmp_path / 'all.parquet'}' (FORMAT parquet)")
    result = optimize(tmp_path, out=tmp_path / "out")
    assert q("SELECT meta, __row, width FROM read_parquet(?)", result.files) == [
        ("mine", 7, 16)
    ]


def test_the_image_column_keeps_no_statistics_and_the_others_do(tmp_path: Path) -> None:
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    result = optimize(tmp_path, out=tmp_path / "out")
    md = pq.ParquetFile(result.files[0]).metadata
    has = {
        md.row_group(0).column(i).path_in_schema: md.row_group(0).column(i).is_stats_set
        for i in range(md.num_columns)
    }
    assert has["image.bytes"] is False
    assert has["id"] and has["width"] and has["label"]


def test_the_file_does_not_hold_each_image_three_times(tmp_path: Path) -> None:
    images = [os.urandom(20_000) for _ in range(100)]
    write(tmp_path / "train.parquet", [(image, 0) for image in images])
    result = optimize(tmp_path, out=tmp_path / "out")
    assert Path(result.files[0]).stat().st_size < sum(map(len, images)) * 1.2


def test_row_group_size_follows_the_size_of_an_image(tmp_path: Path) -> None:
    write(tmp_path / "small.parquet", [(os.urandom(2_000), 0) for _ in range(1200)])
    write(tmp_path / "large.parquet", [(os.urandom(500_000), 0) for _ in range(5)])
    assert auto_row_group_size(str(tmp_path / "small.parquet")) == 1000
    assert auto_row_group_size(str(tmp_path / "large.parquet")) == 100
    result = optimize(tmp_path / "small.parquet", out=tmp_path / "out")
    assert pq.ParquetFile(result.files[0]).metadata.row_group(0).num_rows == 1000
