"""A PyTorch-style dataset over a Selection: decode images and return them with labels."""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Generic, TypeVar, overload, override

import duckdb
from PIL import Image

from duckroom.selection import Selection

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)


# Generic[...] and not `class ImageDataset[T_co]`: the PEP 695 form makes the dataset() overloads
# fail the type check.
class ImageDataset(Generic[T_co]):  # noqa: UP046
    """The images of a Selection, decoded to RGB, with their labels.

    Each process opens one DuckDB connection lazily and reuses it. The connection is
    dropped when the dataset is pickled, so DataLoader workers can receive it.
    Labels are read once; images are decoded with Pillow when accessed.
    """

    images: Selection
    transform: Callable[[Image.Image], T_co] | None
    labels: tuple[int | None, ...]
    connection: duckdb.DuckDBPyConnection | None

    def __init__(
        self,
        images: Selection,
        transform: Callable[[Image.Image], T_co] | None = None,
    ) -> None:
        self.images = images
        self.transform = transform
        self.labels = tuple(images.labels)
        _ = images.places  # read once here, so that every worker gets it
        self.connection = None

    def __len__(self) -> int:
        return len(self.images)

    def __getitem__(self, position: int) -> tuple[Image.Image | T_co, int | None]:
        """Return the image at this position, after transform, and its label."""
        return self._item(self._fetch([position])[0], position)

    def __getitems__(
        self, positions: list[int]
    ) -> list[tuple[Image.Image | T_co, int | None]]:
        """Return several images in one query, in the order asked, with their labels."""
        blobs = self._fetch(positions)
        return [
            self._item(blob, position)
            for blob, position in zip(blobs, positions, strict=True)
        ]

    def _fetch(self, positions: list[int]) -> list[bytes]:
        con = self.connection
        if con is None:
            con = duckdb.connect(config={"threads": 1})
            self.connection = con
        return self.images.fetch(positions, con=con)

    @override
    def __getstate__(
        self,
    ) -> tuple[
        Selection,
        Callable[[Image.Image], T_co] | None,
        tuple[int | None, ...],
    ]:
        return self.images, self.transform, self.labels

    def __setstate__(
        self,
        state: tuple[
            Selection,
            Callable[[Image.Image], T_co] | None,
            tuple[int | None, ...],
        ],
    ) -> None:
        self.images, self.transform, self.labels = state
        self.connection = None

    def _item(
        self, blob: bytes, position: int
    ) -> tuple[Image.Image | T_co, int | None]:
        """Decode one image, apply the transform and add the label at position."""
        with Image.open(io.BytesIO(blob)) as opened:
            image = opened.convert("RGB")
        if self.transform is None:
            return image, self.labels[position]
        return self.transform(image), self.labels[position]


@overload
def dataset(images: Selection, transform: None = None) -> ImageDataset[Image.Image]: ...


@overload
def dataset[T](
    images: Selection, transform: Callable[[Image.Image], T]
) -> ImageDataset[T]: ...


def dataset(
    images: Selection,
    transform: Callable[[Image.Image], object] | None = None,
) -> ImageDataset[object]:
    """Return a PyTorch-style dataset of the images in a Selection.

    dataset[i] is (image, label): image is a PIL RGB image, or the result of transform
    when given; label is the label of the image in the index. Labels are read once.
    The dataset opens one DuckDB connection per process, on demand.
    """
    return ImageDataset(images, transform)
