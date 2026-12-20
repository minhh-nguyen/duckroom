"""Read the metadata of image files, without decoding a pixel."""

import os
from typing import cast

import pyarrow as pa

from duckroom.connection import connect


def read_exif(pattern: str | os.PathLike[str]) -> pa.Table:
    """Return one row per file matching a path or glob: filename, size and the metadata.

    pattern is a file, a folder or a glob (*, **, ~). Only the file headers are read, so a
    file that is not a JPEG or PNG gets format NULL. Rows come in no fixed order: sort the
    table when the order matters. A pattern that matches no file raises duckdb.IOException.
    """
    con = connect()
    try:
        return cast(
            pa.Table,
            con.sql(
                "SELECT * FROM read_exif(?)", params=[os.fspath(pattern)]
            ).to_arrow_table(),
        )
    finally:
        con.close()
