"""Read the metadata of image files, without decoding a pixel."""

import os
import threading
from typing import cast

import pyarrow as pa

from duckroom.connection import connect

# One cached Table per path or pattern, for the life of this process.
_CACHE: dict[str, pa.Table] = {}
_CACHE_LOCKS: dict[str, threading.Lock] = {}
_CACHE_LOCK = threading.Lock()


def cache_key(pattern: str | os.PathLike[str]) -> str:
    """Return the cache key: the absolute pattern or path, with ~ expanded."""
    return os.path.abspath(os.path.expanduser(os.fspath(pattern)))


def key_lock(key: str) -> threading.Lock:
    """Return the lock for one cache key, so the same pattern is read only once."""
    with _CACHE_LOCK:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CACHE_LOCKS[key] = lock
        return lock


def read_exif(pattern: str | os.PathLike[str]) -> pa.Table:
    """Return one row per file matching a path or glob: filename, size and the metadata.

    pattern is a file, a folder pattern or a glob (*, **, ~). Only the file headers are read,
    so a file that is not a JPEG or PNG gets format NULL. Rows come in no fixed order: sort the
    table when the order matters. A pattern that matches no file raises duckdb.IOException.

    The table is cached per pattern for this process: the first call reads the files, later
    calls with the same pattern return the cached table without reading again. Changes on disk
    are not noticed until the process ends.
    """
    key = cache_key(pattern)
    with key_lock(key):
        cached = _CACHE.get(key)
        if cached is not None:
            return cached
        con = connect()
        try:
            table = cast(
                pa.Table,
                con.sql("SELECT * FROM read_exif(?)", params=[key]).to_arrow_table(),
            )
        finally:
            con.close()
        _CACHE[key] = table
        return table
