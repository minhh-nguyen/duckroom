"""Prototype: read one image from the middle of a Snappy page of an original parquet file.

Not part of the duckroom package. The training benchmarks use it to see what Selection.fetch()
could reach before it is written there; docs/index-plan.md explains the idea.

The C++ Snappy library compresses every 64 KiB of raw data on its own. Once we know where each of
these fragments starts, we read and decompress only the ones that hold the image. This is not a
rule of the format, so every page is checked; a page that breaks it is read whole.
"""

import hashlib
import mmap
import os
from dataclasses import dataclass, field
from typing import override

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.parquet as pq

FRAGMENT = 65536
DATA_PAGE, DICTIONARY_PAGE = 0, 2
PLAIN = 0

Ints = npt.NDArray[np.int64]
Thrift = dict[int, "int | bytes | Thrift"]


def varint(data: mmap.mmap | bytes, at: int) -> tuple[int, int]:
    """Return the number at this offset, and the offset after it."""
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 127) << shift
        shift += 7
        if byte < 128:
            return value, at


def encode_varint(value: int) -> bytes:
    out = bytearray()
    while value > 127:
        out.append(value & 127 | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def thrift_struct(data: mmap.mmap | bytes, at: int) -> tuple[Thrift, int]:
    """Read one struct of the Thrift compact protocol: field number -> value."""
    out: Thrift = {}
    number = 0
    while True:
        header = data[at]
        at += 1
        if header == 0:
            return out, at
        kind, delta = header & 15, header >> 4
        if delta:
            number += delta
        else:
            raw, at = varint(data, at)
            number = (raw >> 1) ^ -(raw & 1)
        if kind in (1, 2):  # true, false
            out[number] = int(kind == 1)
        elif kind in (4, 5, 6):  # i16, i32, i64
            raw, at = varint(data, at)
            out[number] = (raw >> 1) ^ -(raw & 1)
        elif kind == 8:  # binary
            length, at = varint(data, at)
            out[number] = bytes(data[at : at + length])
            at += length
        elif kind == 12:  # struct
            out[number], at = thrift_struct(data, at)
        else:
            raise ValueError(f"Unexpected Thrift type {kind} in a page header")


def fragment_starts(data: mmap.mmap, at: int, end: int) -> list[int] | None:
    """Return where each 64 KiB fragment starts in the file, and the end of the page.

    None if a fragment needs data from an earlier one, so it cannot be read on its own.
    """
    total, at = varint(data, at)
    raw = 0
    starts = [at]
    while at < end:
        tag = data[at]
        kind = tag & 3
        at += 1
        if kind == 0:  # literal bytes
            length = tag >> 2
            if length >= 60:
                width = length - 59
                length = int.from_bytes(data[at : at + width], "little")
                at += width
            length += 1
            at += length
        else:  # a copy of earlier bytes
            if kind == 1:
                length = (tag >> 2 & 7) + 4
                offset = (tag >> 5) << 8 | data[at]
                at += 1
            else:
                width = 2 if kind == 2 else 4
                length = (tag >> 2) + 1
                offset = int.from_bytes(data[at : at + width], "little")
                at += width
            if offset > raw % FRAGMENT:
                return None
        before, raw = raw, raw + length
        if raw // FRAGMENT != before // FRAGMENT:
            if raw % FRAGMENT:
                return None
            starts.append(at)
    if raw != total:
        raise ValueError("A Snappy page does not have the length it declares")
    if starts[-1] != end:
        starts.append(end)
    return starts


@dataclass
class Positions:
    """Where the images are. Plain arrays, so it pickles small and fast."""

    # One value per image, in the order of the index.
    page: Ints
    start: Ints  # in the raw page
    size: Ints
    # One value per page.
    file: Ints
    offset: Ints  # of the compressed page in the file
    compressed: Ints
    raw: Ints
    first_mark: Ints  # its fragments are marks[first_mark[p] : first_mark[p + 1]]
    # One value per fragment, plus the end of each page. Empty for a page that is read whole.
    marks: Ints

    def whole_pages(self) -> int:
        return int(np.sum(np.diff(self.first_mark) == 0))


def locate(files: list[str], column: str, md5: list[str]) -> Positions:
    """Find every image of the files. md5 gives the images in the order wanted."""
    pages: list[tuple[int, int, int, int]] = []
    marks: list[int] = []
    first_mark = [0]
    found: dict[str, tuple[int, int, int]] = {}
    codec = pa.Codec("snappy")
    for number, file in enumerate(files):
        with (
            open(file, "rb") as handle,
            mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data,
        ):
            for offset, compressed, raw_size, kind in image_pages(file, data, column):
                page = len(pages)
                pages.append((number, offset, compressed, raw_size))
                marks += fragment_starts(data, offset, offset + compressed) or []
                first_mark.append(len(marks))
                raw = codec.decompress(
                    data[offset : offset + compressed], raw_size, asbytes=True
                )
                # A data page starts with its definition levels: 4 bytes of length, then the levels.
                at = 0 if kind == DICTIONARY_PAGE else 4 + read_length(raw, 0)
                while at < raw_size:
                    size = read_length(raw, at)
                    digest = hashlib.md5(raw[at + 4 : at + 4 + size]).hexdigest()
                    found[digest] = (page, at + 4, size)
                    at += 4 + size
    images = np.array([found[digest] for digest in md5], dtype=np.int64).reshape(-1, 3)
    table = np.array(pages, dtype=np.int64).reshape(-1, 4)
    return Positions(
        *(images[:, i].copy() for i in range(3)),
        *(table[:, i].copy() for i in range(4)),
        first_mark=np.array(first_mark, dtype=np.int64),
        marks=np.array(marks, dtype=np.int64),
    )


def read_length(raw: bytes, at: int) -> int:
    return int.from_bytes(raw[at : at + 4], "little")


def image_pages(
    file: str, data: mmap.mmap, column: str
) -> list[tuple[int, int, int, int]]:
    """List the pages that hold image bytes: offset, compressed size, raw size, page type."""
    out: list[tuple[int, int, int, int]] = []
    md = pq.read_metadata(file)
    for group in range(md.num_row_groups):
        row_group = md.row_group(group)
        chunk = next(
            row_group.column(i)
            for i in range(md.num_columns)
            if row_group.column(i).path_in_schema == column
        )
        if chunk.compression != "SNAPPY":
            raise ValueError(f"{file}: {column} uses {chunk.compression}, not SNAPPY")
        at = (
            chunk.dictionary_page_offset
            if chunk.has_dictionary_page
            else chunk.data_page_offset
        )
        assert at is not None
        end = at + chunk.total_compressed_size
        while at < end:
            header, start = thrift_struct(data, at)
            kind, raw_size, compressed = header[1], header[2], header[3]
            assert isinstance(kind, int)
            assert isinstance(raw_size, int) and isinstance(compressed, int)
            if kind == DICTIONARY_PAGE:
                out.append((start, compressed, raw_size, kind))
            elif kind == DATA_PAGE:
                details = header[5]
                assert isinstance(details, dict)
                if (
                    details[2] == PLAIN
                ):  # else it only holds numbers of dictionary values
                    out.append((start, compressed, raw_size, kind))
            else:
                raise ValueError(f"{file}: page type {kind} is not supported")
            at = start + compressed
    return out


@dataclass
class SeekReader:
    """Read images by their place in the index, opening each file once per process."""

    files: list[str]
    positions: Positions
    handles: dict[int, int] = field(default_factory=dict)

    @override
    def __getstate__(self) -> tuple[list[str], Positions]:
        return self.files, self.positions  # an open file does not survive pickling

    def __setstate__(self, state: tuple[list[str], Positions]) -> None:
        self.files, self.positions = state
        self.handles = {}

    def read(self, image: int) -> bytes:
        at = self.positions
        page, start, size = (
            int(at.page[image]),
            int(at.start[image]),
            int(at.size[image]),
        )
        number, raw_size = int(at.file[page]), int(at.raw[page])
        if number not in self.handles:
            self.handles[number] = os.open(self.files[number], os.O_RDONLY)
        handle = self.handles[number]
        codec = pa.Codec("snappy")
        marks = at.marks[at.first_mark[page] : at.first_mark[page + 1]]
        if len(marks) == 0:
            data = os.pread(handle, int(at.compressed[page]), int(at.offset[page]))
            return codec.decompress(data, raw_size, asbytes=True)[start : start + size]
        first, last = start // FRAGMENT, (start + size - 1) // FRAGMENT + 1
        begin = int(marks[first])
        data = os.pread(handle, int(marks[last]) - begin, begin)
        length = min(last * FRAGMENT, raw_size) - first * FRAGMENT
        # A Snappy block starts with its raw length.
        raw = codec.decompress(encode_varint(length) + data, length, asbytes=True)
        return raw[start - first * FRAGMENT : start - first * FRAGMENT + size]
