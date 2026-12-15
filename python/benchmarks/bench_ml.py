"""The ML baseline: PyArrow and Pillow in one Python process, with every image in RAM."""

import hashlib
import io
import random
from collections.abc import Callable
from typing import cast

import pyarrow as pa
import pyarrow.parquet as pq
from PIL import Image

from benchmarks.bench_common import (
    BATCH,
    ML_LAYOUT,
    SCALES,
    SEED,
    Raw,
    Row,
    copy_bytes,
    decode,
    put,
    timed,
)
from benchmarks.bench_dataset import Bench


class Baseline:
    """The original files read once into Python lists, and the workloads run on them."""

    def __init__(self, bench: Bench, batches: list[list[int]]) -> None:
        self.bench: Bench = bench
        self.batches: list[list[int]] = batches
        self.blobs: list[bytes] = []
        self.labels: list[object] = []

    def load(self) -> None:
        """Read the original files with PyArrow and keep image bytes and labels in RAM."""
        top, _, child = self.bench.image.partition(".")
        arrow = pq.read_table(  # pyright: ignore[reportUnknownMemberType]
            self.bench.sources, columns=[top, self.bench.label]
        )
        column = arrow[top]
        if child:
            fields = [
                cast("pa.StructArray", chunk).field(child) for chunk in column.chunks
            ]
            self.blobs = cast(
                list[bytes],
                pa.concat_arrays(fields).to_pylist(),
            )
        else:
            self.blobs = cast(list[bytes], column.to_pylist())
        self.labels = cast(
            list[object],
            arrow[self.bench.label].to_pylist(),
        )

    # -- the workloads: each returns what the SQL layouts return, or a row count ----

    def filter_by_size(self) -> int:
        threshold = self.bench.size_threshold
        return sum(1 for blob in self.blobs if len(blob) >= threshold)

    def filter_by_width(self) -> int:
        threshold = self.bench.width_threshold
        assert threshold is not None
        count = 0
        for blob in self.blobs:
            with Image.open(io.BytesIO(blob)) as image:
                count += image.width >= threshold
        return count

    def find_duplicates(self) -> int:
        counts: dict[bytes, int] = {}
        for blob in self.blobs:
            digest = hashlib.md5(blob).digest()
            counts[digest] = counts.get(digest, 0) + 1
        return sum(1 for count in counts.values() if count > 1)

    def dataset_stats(self) -> int:
        groups: set[tuple[str | None, int, int]] = set()
        for blob in self.blobs:
            with Image.open(io.BytesIO(blob)) as image:
                groups.add((image.format, image.width, image.height))
        return len(groups)

    def count_by_label(self) -> int:
        counts: dict[object, int] = {}
        for label in self.labels:
            counts[label] = counts.get(label, 0) + 1
        return len(counts)

    def class_ids(self) -> list[int]:
        value = self.bench.class_value
        return [i for i, label in enumerate(self.labels) if label == value]

    def fetch(self, ids: list[int]) -> list[Row]:
        return [(i, self.blobs[i], self.labels[i]) for i in ids]

    def read(self, ids: list[int]) -> list[tuple[bytes, object]]:
        """Read these rows, copying the bytes so that the read is really done."""
        return [(copy_bytes(self.blobs[i]), self.labels[i]) for i in ids]

    def class_subset(self) -> list[Row]:
        ids = self.class_ids()
        return self.fetch(random.Random(SEED + 2).sample(ids, min(32, len(ids))))

    def fetch_1_image(self) -> list[list[Row]]:
        flat = [i for batch in self.batches for i in batch]
        return [self.fetch([i]) for i in flat[:50]]

    def random_epoch_read(self) -> list[list[tuple[bytes, object]]]:
        return [self.read(batch) for batch in self.batches]

    def sequential_read_all_images(self) -> list[tuple[bytes, object]]:
        return self.read(list(range(len(self.blobs))))

    def filter_then_epoch(self) -> list[list[tuple[bytes, object]]]:
        threshold = self.bench.size_threshold
        ids = [i for i, blob in enumerate(self.blobs) if len(blob) >= threshold]
        random.Random(SEED + 3).shuffle(ids)
        return [
            self.read(ids[start : start + BATCH]) for start in range(0, len(ids), BATCH)
        ]

    def random_epoch_read_decode_resize(self) -> None:
        for batch in self.batches:
            for i in batch:
                _ = decode(self.blobs[i])

    def actions(self) -> dict[str, Callable[[], object]]:
        """Every workload by name, with the same names the SQL layouts use."""
        return {
            "fetch_100_ids": lambda: self.fetch(self.bench.sample_ids),
            "class_subset_32": self.class_subset,
            "fetch_1_image": self.fetch_1_image,
            **{
                name: getattr(self, name)
                for name in (
                    "filter_by_size",
                    "filter_by_width",
                    "find_duplicates",
                    "dataset_stats",
                    "count_by_label",
                    "sequential_read_all_images",
                    "random_epoch_read",
                    "filter_then_epoch",
                    "random_epoch_read_decode_resize",
                )
            },
        }

    def check(self, expected: dict[str, int]) -> None:
        """Stop if a row count differs from the one the original layout gave."""
        counts = {
            "filter_by_size": self.filter_by_size,
            "find_duplicates": self.find_duplicates,
            "dataset_stats": self.dataset_stats,
            "class_subset_32": lambda: len(self.class_ids()),
            "fetch_100_ids": lambda: len(self.fetch(self.bench.sample_ids)),
        }
        if self.bench.width_threshold is not None:
            counts["filter_by_width"] = self.filter_by_width
        for name, count in counts.items():
            if name in expected:
                value = count()
                assert (
                    value == expected[name]
                ), f"ml baseline differs for {name}: {value} != {expected[name]}"


def measure_ml(
    bench: Bench, batches: list[list[int]], reps: int, expected: dict[str, int]
) -> Raw:
    """Time the load, then every workload, `reps` times."""
    raw: Raw = []
    baseline = Baseline(bench, batches)
    for rep in range(reps):
        put(raw, "run_ml_load", 1, ML_LAYOUT, rep, timed(baseline.load))
    assert len(baseline.blobs) == bench.rows and len(baseline.labels) == bench.rows
    baseline.check(expected)
    actions = baseline.actions()
    names = bench.workload_names()
    for rep in range(reps):
        for name in names:
            elapsed = timed(actions[name]) / SCALES.get(name, 1)
            put(raw, name, 1, ML_LAYOUT, rep, elapsed)
        print(f"ml baseline repeat {rep + 1}/{reps}", flush=True)
    return raw
