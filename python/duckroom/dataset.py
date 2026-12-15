"""A PyTorch-style dataset over a Selection: decode images and return them with labels."""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Generic, TypeVar, overload

from PIL import Image

from duckroom.selection import Selection

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)


class ImageDataset(Generic[T_co]):
    """The images of a Selection, decoded to RGB, with their labels.

    It keeps no DuckDB connection, so a DataLoader can send it to worker processes.
    Labels are read once; images are decoded with Pillow when they are accessed.
    """

    images: Selection
    transform: Callable[[Image.Image], T_co] | None
    labels: tuple[int | None, ...]

    def __init__(
        self,
        images: Selection,
        transform: Callable[[Image.Image], T_co] | None = None,
    ) -> None:
        self.images = images
        self.transform = transform
        self.labels = tuple(images.labels)

    def __len__(self) -> int:
        return len(self.images)

    def __getitem__(self, position: int) -> tuple[Image.Image | T_co, int | None]:
        """Return the image at this position, after transform, and its label."""
        return self._item(self.images[position], position)

    def __getitems__(
        self, positions: list[int]
    ) -> list[tuple[Image.Image | T_co, int | None]]:
        """Return several images in one query, in the order asked, with their labels."""
        blobs = self.images.fetch(positions)
        return [
            self._item(blob, position)
            for blob, position in zip(blobs, positions, strict=True)
        ]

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
    The dataset holds no DuckDB connection, so DataLoader workers can receive it.
    """
    return ImageDataset(images, transform)
