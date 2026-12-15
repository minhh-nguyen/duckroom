"""Open a DuckDB connection that has the duckroom extension loaded."""

import os

import duckdb

# Path of a local build to use instead of the installed extension, for development.
EXTENSION_VARIABLE = "DUCKROOM_EXTENSION"


def connect() -> duckdb.DuckDBPyConnection:
    """Return a new in-memory connection with duckroom loaded."""
    local_build = os.environ.get(EXTENSION_VARIABLE)
    if local_build:
        # A local build is not signed.
        con = duckdb.connect(config={"allow_unsigned_extensions": "true"})
        path = os.path.abspath(local_build).replace("'", "''")
        _ = con.execute(f"LOAD '{path}'")
        return con

    con = duckdb.connect()
    try:
        _ = con.execute("LOAD duckroom")
    except duckdb.Error as error:
        con.close()
        raise RuntimeError(
            "The duckroom extension is not installed. Run this once in DuckDB: "
            + f"INSTALL duckroom FROM community; or set {EXTENSION_VARIABLE} to a local build."
        ) from error
    return con
