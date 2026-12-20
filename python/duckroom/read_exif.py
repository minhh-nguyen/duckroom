"""Read the metadata of image files, without decoding a pixel."""

import os
from typing import cast

import pyarrow as pa

from duckroom.cache import Cached, norm_path
from duckroom.connection import connect

# One cached Table per path or pattern, for the life of this process.
_CACHE: Cached[str, pa.Table] = Cached()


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


def read_exif(pattern: str | os.PathLike[str]) -> pa.Table:
    """Return one row per file matching a path or glob: filename, size and the metadata.

    pattern is a file, a folder pattern or a glob (*, **, ~). Only the file headers are read,
    so a file that is not a JPEG or PNG gets format NULL. Rows come in no fixed order: sort the
    table when the order matters. A pattern that matches no file raises duckdb.IOException.

    The table is cached per pattern for this process: the first call reads the files, later
    calls with the same pattern return the cached table without reading again. Changes on disk
    are not noticed until the process ends.
    """
    key = norm_path(pattern)
    return _CACHE.get(key, lambda: load_exif(key))
