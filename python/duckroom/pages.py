"""Find where each image lies in a parquet file, and read it without the rest of its page.

A parquet writer compresses many images together in one page. The C++ Snappy library compresses
every 64 KiB of raw data (a fragment) on its own, so a reader can start in the middle of the page.
The Snappy format does not promise this, so every page is checked. Images that cannot be read this
way get no location, and Selection.fetch() reads them through DuckDB.
"""

from __future__ import annotations

import hashlib
import mmap
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

import pyarrow as pa
import pyarrow.parquet as pq

FRAGMENT = 65536
# Numbers from the parquet format: page types, and the encoding of plain values.
DATA_PAGE, DICTIONARY_PAGE, DATA_PAGE_V2 = 0, 2, 3
PLAIN = 0
SNAPPY, UNCOMPRESSED = "SNAPPY", "UNCOMPRESSED"

Thrift = dict[int, "int | bytes | Thrift"]


class UnknownLayoutError(ValueError):
    """The file uses a part of the parquet format this module does not read."""


class Location(NamedTuple):
    """Which bytes of the file to read for one image, and where the image is in them."""

    codec: str  # how those bytes are compressed; a writer may store one page of a file as it is
    read_offset: int
    read_length: int
    raw_length: int  # length after decompression
    skip: int  # the image starts here in the decompressed bytes


@dataclass(frozen=True)
class Page:
    """One page that holds image bytes."""

    start: int  # in the file, after the page header
    end: int
    raw_size: int
    levels: bool  # the values follow a block that says which rows are NULL
    codec: str  # how the page is compressed


def locate(file: str, column: str) -> dict[str, Location]:
    """Return the location of every image of the column by its md5.

    column is the path in the parquet schema, such as "image.bytes". Equal images share one
    location. An image is missing from the result if it can only be read with its whole page.
    """
    metadata = pq.read_metadata(file)
    paths = [metadata.schema.column(i).path for i in range(metadata.num_columns)]
    if metadata.num_rows == 0 or column not in paths:
        return {}
    number = paths.index(column)
    codecs = {
        metadata.row_group(group).column(number).compression
        for group in range(metadata.num_row_groups)
    }
    codec = codecs.pop()
    if codecs or codec not in (SNAPPY, UNCOMPRESSED):
        return {}
    found: dict[str, Location] = {}
    with (
        open(file, "rb") as handle,
        mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data,
    ):
        try:
            for page in image_pages(metadata, data, number, codec):
                locate_in_page(data, page, found)
        # A damaged page can also raise IndexError or a decompression error; DuckDB, which
        # reads these images instead, then reports the damage itself.
        except (UnknownLayoutError, IndexError, OSError, pa.ArrowException):
            return {}
    return found


def image_pages(
    metadata: pq.FileMetaData, data: mmap.mmap, number: int, codec: str
) -> Iterator[Page]:
    """Yield the pages of a column that hold its values as plain bytes."""
    schema = metadata.schema.column(number)
    if schema.max_repetition_level > 0:
        raise UnknownLayoutError("The image column is inside a list")
    nullable = schema.max_definition_level > 0
    for group in range(metadata.num_row_groups):
        chunk = metadata.row_group(group).column(number)
        at = chunk.data_page_offset
        if chunk.has_dictionary_page and chunk.dictionary_page_offset is not None:
            at = min(at, chunk.dictionary_page_offset)
        end = at + chunk.total_compressed_size
        while at < end:
            header, start = thrift_struct(data, at)
            kind, raw_size, compressed = header.get(1), header.get(2), header.get(3)
            if not (
                isinstance(kind, int)
                and isinstance(raw_size, int)
                and isinstance(compressed, int)
            ):
                raise UnknownLayoutError("A page header misses its type or its size")
            at = start + compressed
            if compressed < 0 or at > end:
                raise UnknownLayoutError("A page is larger than its column chunk")
            if kind == DICTIONARY_PAGE:
                yield Page(start, at, raw_size, False, codec)
            elif kind == DATA_PAGE:
                details = header.get(5)
                # Another encoding: usually numbers of values in the dictionary page.
                if isinstance(details, dict) and details.get(2) == PLAIN:
                    yield Page(start, at, raw_size, nullable, codec)
            elif kind == DATA_PAGE_V2:
                details = header.get(8)
                if isinstance(details, dict) and details.get(4) == PLAIN:
                    # The levels come first, without a length and never compressed (the
                    # header gives their lengths); only the values after them are compressed.
                    definition, repetition = details.get(5, 0), details.get(6, 0)
                    if not (
                        isinstance(definition, int) and isinstance(repetition, int)
                    ):
                        raise UnknownLayoutError("A page header has bad level lengths")
                    skipped = definition + repetition
                    if not 0 <= skipped <= compressed:
                        raise UnknownLayoutError(
                            "The levels are longer than their page"
                        )
                    # A writer stores a page as it is when compression does not make it
                    # smaller, so the codec of the file does not describe that page.
                    stored = details.get(7, 1) == 0
                    yield Page(
                        start + skipped,
                        at,
                        raw_size - skipped,
                        False,
                        UNCOMPRESSED if stored else codec,
                    )


def locate_in_page(
    data: mmap.mmap | bytes, page: Page, found: dict[str, Location]
) -> None:
    """Add the location of every image in this page to found."""
    raw = data[page.start : page.end]
    marks: list[int] | None = None
    if page.codec == SNAPPY:
        marks = fragment_starts(raw, page.raw_size)
        if marks is None:
            return
        raw = pa.Codec("snappy").decompress(raw, page.raw_size, asbytes=True)
    if len(raw) != page.raw_size:
        raise UnknownLayoutError("A page payload does not match its declared size")
    # Both the levels and each value start with their length, in 4 bytes.
    at = 4 + int.from_bytes(raw[:4], "little") if page.levels else 0
    if at > len(raw):
        raise UnknownLayoutError("The levels block is longer than its page")
    while at < page.raw_size:
        start = at + 4
        at = start + int.from_bytes(raw[at:start], "little")
        if at > page.raw_size:
            raise UnknownLayoutError("A value is longer than its page")
        digest = hashlib.md5(raw[start:at]).hexdigest()
        if marks is None:
            size = at - start
            found[digest] = Location(UNCOMPRESSED, page.start + start, size, size, 0)
            continue
        first = start // FRAGMENT
        last = max(at - 1, start) // FRAGMENT + 1
        if last >= len(marks):  # an empty image at the end of the page
            continue
        found[digest] = Location(
            codec=SNAPPY,
            read_offset=page.start + marks[first],
            read_length=marks[last] - marks[first],
            raw_length=min(last * FRAGMENT, page.raw_size) - first * FRAGMENT,
            skip=start - first * FRAGMENT,
        )


def fragment_starts(block: bytes, raw_size: int) -> list[int] | None:
    """Return where each fragment of a Snappy block starts, and then the end of the block.

    None if a fragment needs bytes of an earlier one, so it cannot be decompressed alone.
    """
    total, at = varint(block, 0)
    if total != raw_size:
        return None
    raw = 0
    starts = [at]
    while at < len(block):
        tag = block[at]
        kind = tag & 3
        at += 1
        if kind == 0:  # literal bytes
            length = tag >> 2
            if length >= 60:
                width = length - 59
                length = int.from_bytes(block[at : at + width], "little")
                at += width
            length += 1
            at += length
        else:  # a copy of bytes that came before
            if kind == 1:
                length = (tag >> 2 & 7) + 4
                offset = (tag >> 5) << 8 | block[at]
                at += 1
            else:
                width = 2 if kind == 2 else 4
                length = (tag >> 2) + 1
                offset = int.from_bytes(block[at : at + width], "little")
                at += width
            if offset > raw % FRAGMENT:
                return None
        fragment = raw // FRAGMENT
        raw += length
        if raw // FRAGMENT != fragment:
            if raw % FRAGMENT:
                return None
            starts.append(at)
    if raw != raw_size:
        return None
    if starts[-1] != at:  # the last fragment is shorter than the others
        starts.append(at)
    return starts


def read_image(data: bytes, codec: str, raw_length: int, skip: int, size: int) -> bytes:
    """Return the image from the bytes its location names."""
    if codec == SNAPPY:
        # A Snappy block starts with its raw length.
        block = encode_varint(raw_length) + data
        data = pa.Codec("snappy").decompress(block, raw_length, asbytes=True)
    return data[skip : skip + size]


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
    """Write a number 7 bits at a time, the lowest bits first."""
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
            out[number] = data[at : at + length]
            at += length
        elif kind == 12:  # struct
            out[number], at = thrift_struct(data, at)
        else:
            raise UnknownLayoutError(f"Thrift type {kind} in a page header")
