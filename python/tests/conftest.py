from collections.abc import Sequence
from pathlib import Path

import duckdb

DATA = Path(__file__).parents[2] / "test" / "data"
PHOTO = (DATA / "a.jpg").read_bytes()  # 16 px wide, iPhone 15
OTHER = (DATA / "b.jpg").read_bytes()  # 12 px wide, Canon EOS R6
AI_CREATED = (DATA / "metadata" / "ai_xmp_attribute.jpg").read_bytes()
AI_EDITED = (DATA / "metadata" / "ai_xmp_element.jpg").read_bytes()
HEIC_CAMERA = (DATA / "metadata" / "heic_camera.heic").read_bytes()  # 8 x 8 px
HEIC_AI = (
    DATA / "metadata" / "heic_ai.heic"
).read_bytes()  # declares trainedAlgorithmicMedia
# Only an XMP item of another image: a HEIC whose size is unknown
HEIC_NO_SIZE = (DATA / "metadata" / "heic_other_xmp.heic").read_bytes()
HEIC_CUT = HEIC_CAMERA[:24]  # the ftyp box and a little more
WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8L"
CUT_HEADER = b"\xff\xd8\xff\xe0\x00\x10"

Row = tuple[bytes | None, int | None]


def write(file: Path, rows: Sequence[Row], metadata: str = "") -> None:
    """Write a parquet file laid out like a Hub dataset."""
    con = duckdb.connect()
    _ = con.execute(
        "CREATE TABLE t (image STRUCT(bytes BLOB, path VARCHAR), label BIGINT)"
    )
    if rows:
        _ = con.executemany("INSERT INTO t VALUES ({bytes: ?, path: NULL}, ?)", rows)
    _ = con.execute(f"COPY t TO '{file}' (FORMAT parquet{metadata})")
    con.close()
