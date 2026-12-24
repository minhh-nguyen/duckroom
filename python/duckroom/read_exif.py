"""Read the metadata of image files, without decoding a pixel."""

import os
from typing import cast

import duckdb
import pyarrow as pa

from duckroom.cache import Cached, file_stamp
from duckroom.connection import connect

# The path, size and modification time of every file a pattern matches.
Version = tuple[tuple[str, int, int], ...]

# One cached Table per pattern and working folder, for the life of this process.
_CACHE: Cached[tuple[str, str], pa.Table] = Cached()


def load_exif(pattern: str) -> pa.Table:
    """Read the metadata of every file matching pattern from the extension."""
    con = connect()
    try:
        return cast(
            pa.Table,
            con.sql("SELECT * FROM read_exif(?)", params=[pattern]).to_arrow_table(),
        )
    finally:
        con.close()


def version_of(pattern: str) -> Version | None:
    """Return what the files matching pattern look like now, or None if that is unknown."""
    if "://" in pattern:
        return None  # a remote file cannot be checked
    con = duckdb.connect()
    try:
        rows = con.execute("SELECT file FROM glob(?) ORDER BY file", [pattern])
        files = [cast(str, row[0]) for row in rows.fetchall()]
    finally:
        con.close()
    try:
        return tuple((file, *file_stamp(file)) for file in files)
    except OSError:
        return None


def read_exif(pattern: str | os.PathLike[str]) -> pa.Table:
    """Return one row per file matching a path or glob: filename, size and the metadata.

    pattern is a file, a folder pattern or a glob (*, **, ~). Only the file headers are read,
    so a file that is not a JPEG, PNG or HEIC gets format NULL. Rows come in no fixed order: sort the
    table when the order matters. A pattern that matches no file raises duckdb.IOException.

    The table is cached per pattern for this process: later calls return the same table without
    reading the headers again. A file that was added, removed, or changed in size or
    modification time makes the next call read again. Remote patterns are never cached.
    """
    path = os.fspath(pattern)
    version = version_of(path)
    if version is None:
        return load_exif(path)
    # The folder is part of the key: a relative pattern names other files elsewhere.
    return _CACHE.get((path, os.getcwd()), version, lambda: load_exif(path))
