import pickle
from pathlib import Path
from typing import cast

import duckdb
import pytest
from PIL import Image

import duckroom
from duckroom.dataset import ImageDataset, dataset
from duckroom.index import index
from duckroom.selection import open as open_index
from tests.conftest import OTHER, PHOTO, write


@pytest.fixture
def images(tmp_path: Path) -> Path:
    """An index of two images: PHOTO is 16 px wide with label 0, OTHER 12 px with label 1."""
    write(tmp_path / "train.parquet", [(PHOTO, 0), (OTHER, 1)])
    return index(tmp_path, out=tmp_path / "idx" / "index.parquet", classes=["a", "b"])


def width(image: Image.Image) -> int:
    """Return the width of a PIL image."""
    return image.width


def test_dataset_returns_rgb_image_and_label(images: Path) -> None:
    train = dataset(open_index(images))
    assert len(train) == 2
    image, label = train[0]
    assert isinstance(image, Image.Image)
    assert image.mode == "RGB"
    assert width(image) == 16
    assert label == 0
    assert train[1][1] == 1


def test_transform_is_applied_to_each_image(images: Path) -> None:
    train = dataset(open_index(images), transform=width)
    assert train[0] == (16, 0)
    assert train[1] == (12, 1)


def test_getitems_returns_a_batch_in_the_order_asked(images: Path) -> None:
    train = dataset(open_index(images), transform=width)
    assert train.__getitems__([1, 0, 1]) == [(12, 1), (16, 0), (12, 1)]


def test_dataset_survives_pickle(images: Path) -> None:
    train = dataset(open_index(images))
    data = pickle.dumps(train)
    restored = cast(ImageDataset[Image.Image], pickle.loads(data))
    image, label = restored[0]
    assert isinstance(image, Image.Image)
    assert label == 0


def test_dataset_needs_a_label_column(tmp_path: Path) -> None:
    con = duckdb.connect()
    _ = con.execute(
        "CREATE TABLE t (image STRUCT(bytes BLOB, path VARCHAR))",
    )
    _ = con.execute("INSERT INTO t VALUES ({bytes: ?, path: NULL})", [PHOTO])
    source = tmp_path / "train.parquet"
    _ = con.execute(f"COPY t TO '{source}' (FORMAT parquet)")
    con.close()
    index_file = index(source, out=tmp_path / "idx" / "index.parquet")
    with pytest.raises(ValueError, match="no label column"):
        _ = dataset(open_index(index_file))


def test_the_package_exports_dataset() -> None:
    assert duckroom.dataset is dataset
