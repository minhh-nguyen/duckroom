"""Shared by train_in_ram.py: prepare a dataset, then feed a training loop.

Every reader runs the same job: prepare, keep the images with size >= median, drop exact
duplicates, then deliver decoded batches through a PyTorch DataLoader. There is no model: the
numbers say how fast images arrive, which is the part duckroom can change.

Readers:

- ram: all image bytes in a Python list.
- hf: load_dataset(), which writes an Arrow copy of the dataset and reads it at random.
- stream: load_dataset(streaming=True) with a shuffle buffer. No copy, but only a rough shuffle, and
  duplicates stay.
- duckroom: duckroom.index(), open(), filter(), drop_duplicates() and dataset(), as published.
- seek: the same index, with images read from the middle of a page (page_seek.py, a prototype).

Each measurement runs in a new process, so memory and caches of one reader do not help another.
The original files are only read: the benchmark works on clones in a temporary folder.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import glob
import hashlib
import io
import mmap
import multiprocessing as mp
import os
import pickle
import platform
import random
import shutil
import statistics
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol, cast, override

import datasets
import duckdb
import numpy as np
import numpy.typing as npt
import psutil  # pyright: ignore[reportMissingModuleSource]
import pyarrow as pa
import pyarrow.parquet as pq
import torch  # pyright: ignore[reportMissingImports]
from PIL import Image
from torch.utils.data import DataLoader, Sampler  # pyright: ignore[reportMissingImports]
from torch.utils.data import Dataset as TorchDataset  # pyright: ignore[reportMissingImports]

import duckroom
from benchmarks.page_seek import SeekReader, locate

BATCH, SIZE, SEED = 32, 224, 0
SHUFFLE_BUFFER = 1000
READERS = ("ram", "hf", "stream", "duckroom", "seek")
MAX_COLD = 0.05  # a "cold" file may have this share of its bytes in memory

Array = npt.NDArray[np.float32]
Ints = npt.NDArray[np.int64]
Item = tuple[Array, int]
Batch = tuple[torch.Tensor, torch.Tensor]


@dataclass(frozen=True)
class Config:
    files: list[str]  # the clones in the work folder
    column: str  # path of the image bytes in the parquet schema, e.g. image.bytes
    label: str
    min_size: int
    work: str
    cold: bool
    sample: int  # images per epoch; 0 means all that are kept

    @property
    def image(self) -> str:
        return self.column.partition(".")[0]


# -- files: in memory, or not -----------------------------------------------------------


def clone(source: str, target: str) -> None:
    """Give target the content of source without using more disk, and not in the page cache."""
    if platform.system() != "Darwin":
        os.symlink(os.path.realpath(source), target)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.clonefile(os.fsencode(os.path.realpath(source)), os.fsencode(target), 0):
        raise SystemExit(
            f"cannot clone {source}: {os.strerror(ctypes.get_errno())}. "
            + "Pass --work with a folder on the same disk as the dataset"
        )


def make_cold(files: list[str]) -> None:
    """Take these work files out of the page cache, without sudo.

    macOS caches per file, so a new clone of a file starts with nothing in memory. Linux can be
    asked to forget a file.
    """
    for file in files:
        if platform.system() == "Darwin":
            fresh = file + ".fresh"
            clone(file, fresh)
            os.replace(fresh, file)
        else:
            handle = os.open(file, os.O_RDONLY)
            os.posix_fadvise(handle, 0, 0, os.POSIX_FADV_DONTNEED)
            os.close(handle)


def make_warm(files: list[str]) -> None:
    for file in files:
        with open(file, "rb") as handle:
            while handle.read(1 << 24):
                pass


def cached_bytes(files: list[str]) -> int:
    """Return how many bytes of these files are in the page cache (mincore)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.restype = ctypes.c_void_p
    libc.mmap.argtypes = [
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int64,
    ]
    libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p]
    failed = ctypes.c_void_p(-1).value
    total = 0
    for file in files:
        size = os.path.getsize(file)
        handle = os.open(file, os.O_RDONLY)
        address = libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, handle, 0)
        os.close(handle)
        if address == failed:
            raise OSError(ctypes.get_errno(), f"mmap failed for {file}")
        pages = (size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
        flags = ctypes.create_string_buffer(pages)
        result = libc.mincore(address, size, flags)
        libc.munmap(address, size)
        if result:
            raise OSError(ctypes.get_errno(), f"mincore failed for {file}")
        used = np.frombuffer(flags.raw, dtype=np.uint8, count=pages) & 1
        total += min(size, int(used.sum()) * mmap.PAGESIZE)
    return total


def total_bytes(files: list[str]) -> int:
    return sum(os.path.getsize(file) for file in files)


# -- reading images ---------------------------------------------------------------------


def to_array(image: Image.Image) -> Array:
    """Resize and turn into a CHW float array: the work every reader does per image."""
    pixels = np.asarray(image.resize((SIZE, SIZE)), dtype=np.float32)
    return pixels.transpose(2, 0, 1) / np.float32(255)


def decode(blob: bytes) -> Array:
    with Image.open(io.BytesIO(blob)) as opened:
        return to_array(opened.convert("RGB"))


class Reader(Protocol):
    def read_many(self, positions: list[int]) -> list[bytes]: ...


class RamReader:
    def __init__(self, blobs: list[bytes]) -> None:
        self.blobs: list[bytes] = blobs

    def read_many(self, positions: list[int]) -> list[bytes]:
        return [self.blobs[position] for position in positions]


class ArrowReader:
    """Random reads from the Arrow files load_dataset() wrote; they are memory-mapped."""

    def __init__(self, files: list[str], image: str, ids: Ints) -> None:
        parts = [datasets.Dataset.from_file(file) for file in files]
        rows = datasets.concatenate_datasets(parts).select_columns([image])
        self.rows: datasets.Dataset = rows.cast_column(
            image, datasets.Image(decode=False)
        )
        self.image: str = image
        self.ids: Ints = ids

    def read_many(self, positions: list[int]) -> list[bytes]:
        rows = self.rows[[int(self.ids[position]) for position in positions]]
        return [cast(dict[str, bytes], value)["bytes"] for value in rows[self.image]]


class PageReader:
    def __init__(self, seek: SeekReader) -> None:
        self.seek: SeekReader = seek

    def read_many(self, positions: list[int]) -> list[bytes]:
        return [self.seek.read(position) for position in positions]


class Images(TorchDataset[Item]):
    """Decoded images of a reader, with their labels."""

    def __init__(self, reader: Reader, labels: Ints) -> None:
        self.reader: Reader = reader
        self.labels: Ints = labels

    def __len__(self) -> int:
        return len(self.labels)

    @override
    def __getitem__(self, index: int) -> Item:
        return self.__getitems__([index])[0]

    def __getitems__(self, positions: list[int]) -> list[Item]:
        blobs = self.reader.read_many(positions)
        return [
            (decode(blob), int(self.labels[position]))
            for blob, position in zip(blobs, positions, strict=True)
        ]


# -- preparing each reader --------------------------------------------------------------


@dataclass
class Prepared:
    """What a reader needs to start an epoch, saved to disk between processes."""

    ids: Ints  # the images kept, as row numbers over all files
    labels: Ints
    files: list[str]  # the large files it reads during an epoch
    prepare_s: float
    clean_s: float
    extra_bytes: int  # new files on disk
    payload: object = None  # duckroom: its dataset; seek: its SeekReader
    digest: str = ""  # checksum of a few images, to compare the readers


def keep(blobs: Iterable[bytes | None], min_size: int) -> Ints:
    """The cleaning step in plain Python: large enough, and not seen before."""
    seen: set[bytes] = set()
    ids: list[int] = []
    for number, blob in enumerate(blobs):
        if blob is None or len(blob) < min_size:
            continue
        digest = hashlib.md5(blob).digest()
        if digest not in seen:
            seen.add(digest)
            ids.append(number)
    return np.array(ids, dtype=np.int64)


def load_lists(config: Config) -> tuple[list[bytes], Ints]:
    table = pq.read_table(config.files, columns=[config.image, config.label])
    column = table[config.image]
    child = config.column.partition(".")[2]
    if child:
        chunks = cast("list[pa.StructArray]", column.chunks)
        column = pa.chunked_array([chunk.field(child) for chunk in chunks])
    blobs = cast(list[bytes], column.to_pylist())
    return blobs, np.array(table[config.label].to_pylist(), dtype=np.int64)


def prepare_ram(config: Config) -> Prepared:
    start = time.perf_counter()
    blobs, labels = load_lists(config)
    loaded = time.perf_counter()
    ids = keep(blobs, config.min_size)
    done = time.perf_counter()
    return Prepared(
        ids, labels[ids], config.files, loaded - start, done - loaded, extra_bytes=0
    )


def prepare_hf(config: Config) -> Prepared:
    start = time.perf_counter()
    rows = datasets.load_dataset(
        "parquet",
        data_files=config.files,
        split="train",
        cache_dir=os.path.join(config.work, "hf"),
    )
    loaded = time.perf_counter()
    images = rows.select_columns([config.image])
    images = images.cast_column(config.image, datasets.Image(decode=False))

    def blobs() -> Iterator[bytes | None]:
        for first in range(0, len(images), 256):
            for value in images[first : first + 256][config.image]:
                yield cast(dict[str, bytes], value)["bytes"] if value else None

    ids = keep(blobs(), config.min_size)
    done = time.perf_counter()
    files = [str(item["filename"]) for item in rows.cache_files]
    labels = np.array(
        rows.select_columns([config.label])[:][config.label], dtype=np.int64
    )
    return Prepared(
        ids,
        labels[ids],
        files,
        loaded - start,
        done - loaded,
        extra_bytes=total_bytes(files),
    )


def prepare_stream(config: Config) -> Prepared:
    # Nothing to prepare: the size filter runs while training, and duplicates stay.
    empty = np.array([], dtype=np.int64)
    return Prepared(empty, empty, config.files, 0.0, 0.0, extra_bytes=0)


def prepare_duckroom(config: Config, seek: bool) -> Prepared:
    path = os.path.join(config.work, "seek.parquet" if seek else "index.parquet")
    Path(path).unlink(missing_ok=True)
    start = time.perf_counter()
    _ = duckroom.index(
        config.files[0] if len(config.files) == 1 else folder_glob(config),
        out=path,
        image=config.image,
        label=config.label,
    )
    indexed = time.perf_counter()
    chosen = duckroom.open(path).filter(min_size=config.min_size).drop_duplicates()
    dataset = duckroom.dataset(chosen, transform=to_array)
    done = time.perf_counter()
    prepared = Prepared(
        np.array(chosen.ids, dtype=np.int64),
        np.array(dataset.labels, dtype=np.int64),
        config.files,
        indexed - start,
        done - indexed,
        extra_bytes=os.path.getsize(path),
        payload=dataset,
    )
    if not seek:
        return prepared
    start = time.perf_counter()
    with duckdb.connect() as con:
        rows = con.execute(
            "SELECT md5 FROM read_parquet(?) ORDER BY id", [path]
        ).fetchall()
    md5 = [cast(str, rows[image][0]) for image in chosen.ids]
    positions = locate(config.files, config.column, md5)
    prepared.prepare_s += time.perf_counter() - start
    saved = os.path.join(config.work, "positions.npz")
    # The prefix keeps the field "file" apart from the parameter of the same name.
    arrays = cast("dict[str, Ints]", vars(positions))
    np.savez_compressed(
        saved, allow_pickle=False, **{f"at_{name}": a for name, a in arrays.items()}
    )
    prepared.extra_bytes += os.path.getsize(saved)
    prepared.payload = SeekReader(config.files, positions)
    if positions.whole_pages():
        print(f"seek: {positions.whole_pages()} pages can only be read whole")
    return prepared


def folder_glob(config: Config) -> str:
    return os.path.join(glob.escape(os.path.dirname(config.files[0])), "*.parquet")


PREPARE: dict[str, Callable[[Config], Prepared]] = {
    "ram": prepare_ram,
    "hf": prepare_hf,
    "stream": prepare_stream,
    "duckroom": partial(prepare_duckroom, seek=False),
    "seek": partial(prepare_duckroom, seek=True),
}


def open_images(
    name: str, config: Config, prepared: Prepared
) -> TorchDataset[Item] | duckroom.ImageDataset[Array]:
    """Return the reader's dataset: position i is the i-th image kept, for every reader."""
    if name == "duckroom":
        return cast("duckroom.ImageDataset[Array]", prepared.payload)
    if name == "seek":
        reader: Reader = PageReader(cast(SeekReader, prepared.payload))
    elif name == "hf":
        reader = ArrowReader(prepared.files, config.image, prepared.ids)
    else:
        blobs, _ = load_lists(config)
        reader = RamReader([blobs[int(image)] for image in prepared.ids])
    return Images(reader, prepared.labels)


def sample_digest(name: str, config: Config, prepared: Prepared) -> str:
    """Checksum the bytes of up to 64 images, so the readers can be compared."""
    count = len(prepared.ids)
    positions = random.Random(SEED + 1).sample(range(count), min(64, count))
    images = open_images(name, config, prepared)
    if isinstance(images, Images):
        blobs = images.reader.read_many(positions)
    else:
        blobs = cast("duckroom.ImageDataset[Array]", images).images.fetch(positions)
    total = hashlib.md5()
    for blob in blobs:
        total.update(hashlib.md5(blob).digest())
    return total.hexdigest()


def run_prepare(name: str, config: Config, out: str) -> None:
    datasets.disable_progress_bars()
    (make_cold if config.cold else make_warm)(config.files)
    prepared = PREPARE[name](config)
    if name != "stream":
        prepared.digest = sample_digest(name, config, prepared)
    with open(out, "wb") as file:
        pickle.dump(prepared, file)


# -- one epoch --------------------------------------------------------------------------


class Batches(Sampler[list[int]]):
    """Hand out a list of batches that can be replaced between two epochs."""

    def __init__(self, batches: list[list[int]]) -> None:
        super().__init__()
        self.batches: list[list[int]] = batches

    @override
    def __iter__(self) -> Iterator[list[int]]:
        return iter(self.batches)

    def __len__(self) -> int:
        return len(self.batches)


class SharedArray(Protocol):
    def __getitem__(self, index: int) -> float: ...
    def __setitem__(self, index: int, value: float) -> None: ...


def watch_memory(peaks: SharedArray, slot: int) -> None:
    """Keep this process's highest own memory in peaks[slot], from a background thread.

    Own memory (USS) leaves out pages shared with other processes.
    """
    process = psutil.Process()

    def watch() -> None:
        while True:
            peaks[slot] = max(peaks[slot], float(process.memory_full_info().uss))
            time.sleep(0.25)

    threading.Thread(target=watch, daemon=True).start()


def start_worker(peaks: SharedArray, worker: int) -> None:
    watch_memory(peaks, worker + 1)


def large_enough(value: dict[str, bytes] | None, min_size: int) -> bool:
    return value is not None and len(value["bytes"]) >= min_size


def collate_rows(rows: list[dict[str, object]], image: str, label: str) -> Batch:
    """Decode a batch of streamed rows; this runs in the worker, like the other readers."""
    arrays = [decode(cast(dict[str, bytes], row[image])["bytes"]) for row in rows]
    labels = [cast(int, row[label]) for row in rows]
    return torch.from_numpy(np.stack(arrays)), torch.tensor(labels)


def stream_loader(
    config: Config, workers: int, start: Callable[[int], None]
) -> tuple[Iterable[Batch], int]:
    rows = cast(
        datasets.IterableDataset,
        datasets.load_dataset(
            "parquet", data_files=config.files, split="train", streaming=True
        ),
    )
    # One shard per row group instead of per file, as the documentation advises for few files.
    rows = rows.reshard()
    rows = rows.select_columns([config.image, config.label])
    rows = rows.cast_column(config.image, datasets.Image(decode=False))
    rows = rows.shuffle(seed=SEED, buffer_size=SHUFFLE_BUFFER)
    rows = rows.filter(
        large_enough,
        input_columns=[config.image],
        fn_kwargs={"min_size": config.min_size},
    )
    # A worker reads whole shards, so more workers than shards would do nothing.
    used = min(workers, rows.num_shards)
    loader = DataLoader(
        cast("TorchDataset[dict[str, object]]", cast(object, rows)),
        batch_size=BATCH,
        num_workers=used,
        collate_fn=partial(collate_rows, image=config.image, label=config.label),
        worker_init_fn=start,
        multiprocessing_context="spawn" if used else None,
    )
    return cast("Iterable[Batch]", loader), used


def image_loader(
    name: str,
    config: Config,
    prepared: Prepared,
    workers: int,
    start: Callable[[int], None],
) -> Iterable[Batch]:
    """Return a loader whose workers are already running, so their start is not timed."""
    order = list(range(len(prepared.ids)))
    random.Random(SEED).shuffle(order)
    count = min(config.sample or len(order), len(order))
    chosen, rest = order[:count], order[count:] or order
    # One image per worker wakes it up. These images are not in the sample when there are others.
    batches = Batches([[image] for image in rest[: max(1, workers)]])
    loader = DataLoader(
        cast("TorchDataset[Item]", open_images(name, config, prepared)),
        batch_sampler=batches,
        num_workers=workers,
        persistent_workers=workers > 0,
        worker_init_fn=start,
        multiprocessing_context="spawn" if workers else None,
    )
    for _ in loader:
        pass
    batches.batches = [chosen[i : i + BATCH] for i in range(0, count, BATCH)]
    return cast("Iterable[Batch]", loader)


def run_epoch(name: str, config: Config, state: str, workers: int, out: str) -> None:
    """Measure one epoch, and write the numbers to out."""
    datasets.disable_progress_bars()
    with open(state, "rb") as file:
        prepared = cast(Prepared, pickle.load(file))
    if config.cold:
        make_cold(prepared.files)
        share = cached_bytes(prepared.files) / total_bytes(prepared.files)
        if share > MAX_COLD:
            raise SystemExit(f"{share:.0%} of the files is still in memory, not cold")
    else:
        make_warm(prepared.files)

    peaks = cast(
        SharedArray, cast(object, mp.get_context("spawn").Array("d", workers + 1))
    )
    watch_memory(peaks, 0)
    start_one = partial(start_worker, peaks)
    used = workers
    if name == "stream":
        loader, used = stream_loader(config, workers, start_one)
        limit = config.sample or None
    else:
        loader = image_loader(name, config, prepared, workers, start_one)
        limit = None

    before = cached_bytes(prepared.files) if config.cold else 0
    images = first_images = 0
    first = 0.0
    start = time.perf_counter()
    for pixels, _labels in loader:
        images += len(pixels)
        if not first:
            first, first_images = time.perf_counter() - start, images
        if limit is not None and images >= limit:
            break
    total = time.perf_counter() - start
    # Without the first batch: for stream it includes starting workers and filling the buffer.
    rest = images - first_images
    rate = rest / (total - first) if rest else images / total
    values: dict[str, float] = {
        "images": images,
        "images_per_s": rate,
        "first_batch_ms": first * 1000,
        "workers_used": used,
        "memory_mb": sum(peaks[slot] for slot in range(workers + 1)) / 1e6,
    }
    if config.cold:
        # Opening a reader can already load its files; then the epoch was not measured cold.
        values["at_start_mb"] = before / 1e6
        values["pulled_mb"] = (cached_bytes(prepared.files) - before) / 1e6
    with open(out, "wb") as file:
        pickle.dump(values, file)


# -- the whole run ----------------------------------------------------------------------


def in_new_process(target: Callable[..., None], *args: object) -> None:
    process = mp.get_context("spawn").Process(target=target, args=args)
    process.start()
    process.join()
    if process.exitcode:
        raise SystemExit(f"{args[0]} failed with exit code {process.exitcode}")


def load_pickle(path: str) -> object:
    with open(path, "rb") as file:
        return cast(object, pickle.load(file))


def median_size(files: list[str], column: str) -> int:
    with duckdb.connect() as con:
        row = con.execute(
            f"SELECT quantile_disc(octet_length({column}), 0.5) FROM read_parquet(?)",
            [files],
        ).fetchone()
    assert row is not None
    return cast(int, row[0])


def parse_args(
    description: str | None, readers: tuple[str, ...], sample: int
) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    _ = parser.add_argument("files", help="parquet file, or a quoted glob of shards")
    _ = parser.add_argument("--out", type=Path, required=True, help="folder for CSVs")
    _ = parser.add_argument("--image", default="image.bytes", help="image bytes column")
    _ = parser.add_argument("--label", default="label", help="label column")
    _ = parser.add_argument("--readers", default=",".join(readers))
    _ = parser.add_argument("--workers", default="0,4,8", help="DataLoader workers")
    _ = parser.add_argument("--reps", type=int, default=3, help="epochs per cell")
    _ = parser.add_argument(
        "--sample", type=int, default=sample, help="images per epoch, 0 for all"
    )
    _ = parser.add_argument("--work", type=Path, help="folder for temporary files")
    return parser.parse_args()


def run(args: argparse.Namespace, allowed: tuple[str, ...], cold: bool) -> None:
    """Prepare every reader once, then time the epochs in a random order."""
    names = [name for name in cast(str, args.readers).split(",") if name]
    if not names or not set(names) <= set(allowed):
        raise SystemExit(f"bad --readers; choose from {', '.join(allowed)}")
    workers = [int(text) for text in cast(str, args.workers).split(",")]
    reps, sample = cast(int, args.reps), cast(int, args.sample)
    if reps < 1 or sample < 0 or min(workers) < 0:
        raise SystemExit("--reps must be at least 1; --sample and --workers at least 0")
    sources = sorted(glob.glob(os.path.expanduser(cast(str, args.files))))
    if not sources:
        raise SystemExit(f"no file matches {cast(str, args.files)}")
    column = cast(str, args.image)

    with tempfile.TemporaryDirectory(dir=cast("Path | None", args.work)) as work:
        os.mkdir(os.path.join(work, "data"))
        files = [os.path.join(work, "data", os.path.basename(f)) for f in sources]
        for source, file in zip(sources, files, strict=True):
            clone(source, file)
        need, free = 1.2 * total_bytes(sources), shutil.disk_usage(work).free
        if "hf" in names and need > free:
            raise SystemExit(
                f"hf writes a copy: it needs {need / 1e9:.0f} GB, {free / 1e9:.0f} GB are free"
            )
        config = Config(
            files,
            column,
            cast(str, args.label),
            median_size(sources, column),
            work,
            cold,
            sample,
        )
        ready: dict[str, Prepared] = {}
        for name in names:
            print(f"prepare {name}", flush=True)
            state = os.path.join(work, f"{name}.state")
            in_new_process(run_prepare, name, config, state)
            ready[name] = cast(Prepared, load_pickle(state))
        check_same(ready)

        raw: list[tuple[str, int, int, str, float]] = []
        order = random.Random(SEED)
        result = os.path.join(work, "epoch.result")
        for rep in range(reps):
            cells = [(name, count) for name in names for count in workers]
            order.shuffle(cells)
            for name, count in cells:
                state = os.path.join(work, f"{name}.state")
                in_new_process(run_epoch, name, config, state, count, result)
                values = cast(dict[str, float], load_pickle(result))
                raw += [(name, count, rep, key, v) for key, v in values.items()]
                print(
                    f"repeat {rep + 1}/{reps}  {name:9} workers={count}  "
                    + f"{values['images_per_s']:8.0f} images/s",
                    flush=True,
                )
    write(cast(Path, args.out), raw, ready, config, sources, reps)


def check_same(ready: dict[str, Prepared]) -> None:
    """Stop unless every reader kept the same images and reads the same bytes."""
    exact = {name: state for name, state in ready.items() if name != "stream"}
    if not exact:
        return
    first_name, first = next(iter(exact.items()))
    for name, state in exact.items():
        if not np.array_equal(state.ids, first.ids):
            raise SystemExit(f"{name} and {first_name} kept different images")
        if not np.array_equal(state.labels, first.labels):
            raise SystemExit(f"{name} and {first_name} have different labels")
        if state.digest != first.digest:
            raise SystemExit(f"{name} and {first_name} read different bytes")


def write(
    out: Path,
    raw: list[tuple[str, int, int, str, float]],
    ready: dict[str, Prepared],
    config: Config,
    sources: list[str],
    reps: int,
) -> None:
    """Write raw.csv, summary.csv and environment.csv, and print the summary."""
    out.mkdir(parents=True, exist_ok=True)
    save(out / "raw.csv", ["reader", "workers", "repeat", "metric", "value"], raw)

    groups: dict[tuple[str, int], dict[str, list[float]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for name, count, _rep, metric, value in raw:
        groups[name, count][metric].append(value)
    header = ["reader", "workers", "workers_used", "prepare_s", "clean_s"]
    header += ["extra_disk_mb", "first_batch_ms", "images_per_s", "min", "max"]
    header += ["memory_mb", "at_start_mb", "pulled_mb", "images"]
    rows: list[tuple[object, ...]] = []
    for (name, count), found in sorted(groups.items(), key=lambda g: (g[0][1], g[0])):
        state = ready[name]
        middle = {key: statistics.median(values) for key, values in found.items()}
        rows.append(
            (
                name,
                count,
                int(middle["workers_used"]),
                f"{state.prepare_s:.3f}",
                f"{state.clean_s:.3f}",
                f"{state.extra_bytes / 1e6:.2f}",
                f"{middle['first_batch_ms']:.0f}",
                f"{middle['images_per_s']:.0f}",
                f"{min(found['images_per_s']):.0f}",
                f"{max(found['images_per_s']):.0f}",
                f"{middle['memory_mb']:.0f}",
                f"{middle['at_start_mb']:.0f}" if "at_start_mb" in middle else "",
                f"{middle['pulled_mb']:.0f}" if "pulled_mb" in middle else "",
                int(middle["images"]),
            )
        )
    save(out / "summary.csv", header, rows)

    ram = psutil.virtual_memory().total
    size = total_bytes(sources)
    settings: list[tuple[str, object]] = [
        ("date", time.strftime("%Y-%m-%d")),
        ("files", ", ".join(os.path.basename(file) for file in sources)),
        ("dataset_gb", f"{size / 1e9:.2f}"),
        ("ram_gb", f"{ram / 1e9:.1f}"),
        ("larger_than_ram", "yes" if size > ram else "no"),
        ("files_at_start", "not in memory" if config.cold else "in the page cache"),
        ("min_size_bytes", config.min_size),
        ("sample", config.sample or "all"),
        ("batch_size", BATCH),
        ("decode_size", f"{SIZE}x{SIZE}"),
        ("shuffle_buffer", SHUFFLE_BUFFER),
        ("repeats", reps),
        ("seed", SEED),
        ("cores", os.cpu_count()),
        ("os", platform.platform()),
        ("python", platform.python_version()),
        ("torch", torch.__version__),
        ("datasets", datasets.__version__),
        ("duckdb", duckdb.__version__),
        ("pyarrow", pa.__version__),
    ]
    save(out / "environment.csv", ["setting", "value"], settings)
    texts = [header, *([str(value) for value in row] for row in rows)]
    widths = [max(len(row[i]) for row in texts) for i in range(len(header))]
    print()
    for row in texts:
        print("  ".join(text.rjust(w) for text, w in zip(row, widths, strict=True)))


def save(path: Path, header: list[str], rows: Iterable[tuple[object, ...]]) -> None:
    with path.open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    print("wrote", path)
