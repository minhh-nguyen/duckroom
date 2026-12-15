"""Run with DUCKROOM_EXTENSION set to the local build: see the README."""

import json
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from duckroom.optimize import optimize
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
    ids = [
        row[0] for row in q("SELECT id FROM read_parquet(?) ORDER BY id", result.files)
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
    assert column.has_column_index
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
    written = json.loads(kept[b"huggingface"])["info"]["features"]  # pyright: ignore[reportAny]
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
    assert result.files == [str(out / "part-00000.parquet")]


def test_a_column_name_the_output_needs_is_an_error(tmp_path: Path) -> None:
    with duckdb.connect() as con:
        _ = con.execute("CREATE TABLE t (image BLOB, id BIGINT)")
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
    assert schema.field("device").type == pa.string()  # pyright: ignore[reportUnknownMemberType]
    assert q("SELECT count(*), count(device) FROM read_parquet(?)", result.files) == [
        (150, 50)
    ]
