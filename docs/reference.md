# Reference

duckroom registers five SQL functions. This page describes version 0.3.0. Version 0.1.0 has
`read_exif` and `image_metadata` only, and reads JPEG and PNG files. To see the version you have, and
to update it:

```sql
SELECT extension_version FROM duckdb_extensions() WHERE extension_name = 'duckroom';
UPDATE EXTENSIONS (duckroom);  -- then restart DuckDB
```

| Function                                   | Kind   | Input                         | Returns                                     |
| ------------------------------------------ | ------ | ----------------------------- | ------------------------------------------- |
| `read_exif(pattern)`                       | table  | a path or glob                | one row per file, the metadata columns      |
| `image_metadata(blob)`                     | scalar | image bytes in a `BLOB`       | the same columns as one `STRUCT`            |
| `read_varint(blob, offset)`                | scalar | a `BLOB` and a 0-based offset | one unsigned varint as `UBIGINT`, or `NULL` |
| `read_parquet_image(...)`                  | scalar | file, codec and byte range    | the image bytes as a `BLOB`, see below      |
| `parquet_image_locations(pattern, column)` | table  | a path or glob and a column   | one row per image: where it lies, see below |

`duckdb_functions()` lists a description and an example for each.

## `read_exif`

`read_exif(pattern)` takes a file path or a glob (`*`, `**`, `~`) and returns one row per file.

| Column              | Type        | Meaning                                                                                                              |
| ------------------- | ----------- | -------------------------------------------------------------------------------------------------------------------- |
| `filename`          | `VARCHAR`   | path of the file, as matched                                                                                         |
| `size`              | `BIGINT`    | file size in bytes                                                                                                   |
| `format`            | `VARCHAR`   | `jpeg`, `png` or `heic`, detected from the first bytes; `NULL` for any other file                                    |
| `width`, `height`   | `INTEGER`   | pixels, from JPEG `SOF`, PNG `IHDR` or the HEIC `ispe` of the primary image                                          |
| `orientation`       | `INTEGER`   | EXIF `Orientation`, 1 to 8 (1 as stored, 6 turn 90° clockwise, 8 counter-clockwise, 3 turn 180°)                     |
| `brand`             | `VARCHAR`   | camera maker, EXIF `Make`, e.g. `Apple`                                                                              |
| `device`            | `VARCHAR`   | camera model, EXIF `Model`, e.g. `iPhone 11`                                                                         |
| `lens`              | `VARCHAR`   | EXIF `LensModel`                                                                                                     |
| `software`          | `VARCHAR`   | the program that wrote the file, EXIF `Software`                                                                     |
| `taken_at`          | `TIMESTAMP` | first valid of `DateTimeOriginal`, `DateTimeDigitized`, `DateTime`; camera local time                                |
| `taken_at_utc`      | `TIMESTAMP` | `taken_at` in UTC, from the offset tag (EXIF 2.31); `NULL` without a valid offset                                    |
| `latitude`          | `DOUBLE`    | EXIF GPS, decimal degrees (north and east positive); `NULL` without a valid position, or at 0, 0                     |
| `longitude`         | `DOUBLE`    | the same                                                                                                             |
| `altitude`          | `DOUBLE`    | meters, below sea level negative                                                                                     |
| `iso`               | `INTEGER`   | ISO sensitivity                                                                                                      |
| `f_number`          | `DOUBLE`    | aperture, e.g. `1.8` for f/1.8                                                                                       |
| `exposure_time`     | `DOUBLE`    | seconds, e.g. `0.004` for 1/250 s                                                                                    |
| `focal_length`      | `DOUBLE`    | millimeters                                                                                                          |
| `focal_length_35mm` | `INTEGER`   | the 35 mm film equivalent                                                                                            |
| `flash`             | `BOOLEAN`   | whether the flash fired                                                                                              |
| `title`             | `VARCHAR`   | XMP `dc:title`, default language                                                                                     |
| `author`            | `VARCHAR`   | first XMP `dc:creator`                                                                                               |
| `keywords`          | `VARCHAR[]` | XMP `dc:subject`, e.g. `[lake, sunset]`                                                                              |
| `has_c2pa`          | `BOOLEAN`   | the file carries a C2PA manifest (not verified); `false` for a JPEG, PNG or HEIC without one; `NULL` for other files |
| `source_type`       | `VARCHAR`   | the IPTC digital source type the file declares, e.g. `digitalCapture`, `trainedAlgorithmicMedia`                     |
| `generator`         | `VARCHAR`   | the tool that wrote the C2PA manifest, e.g. `Google C2PA Core Generator Library`                                     |

A column is `NULL` when the file does not have the field or its value is outside the standard (for example an `orientation` not in 1 to 8).

- The format comes from the file's contents, not its name: a text file named `photo.jpg` gets
  `format = NULL`. A damaged file or one without metadata gives `NULL`, not an error.
- A file that cannot be opened or read, for example without read permission, still gives its row:
  `filename` is set and the other columns are `NULL` (since 0.3.0).
- A pattern that matches no file stops the query with `No files found that match the pattern`.
- Files are read on several threads, so rows come out in no fixed order: add `ORDER BY` when the
  order matters.
- Only the columns a query uses are read: `count(*)` or `SELECT filename` opens no file, and `size`
  alone opens each file but reads nothing from it.

With the test images in `test/data/`:

```sql
SELECT filename, brand, device, taken_at, width, height, format
FROM read_exif('test/data/*') WHERE format IS NOT NULL ORDER BY filename;
```

```
┌───────────────────────┬─────────┬──────────────┬─────────────────────┬───────┬────────┬─────────┐
│       filename        │  brand  │    device    │      taken_at       │ width │ height │ format  │
│        varchar        │ varchar │   varchar    │      timestamp      │ int32 │ int32  │ varchar │
├───────────────────────┼─────────┼──────────────┼─────────────────────┼───────┼────────┼─────────┤
│ test/data/a.jpg       │ Apple   │ iPhone 15    │ 2025-07-14 09:30:00 │    16 │     12 │ jpeg    │
│ test/data/b.jpg       │ Canon   │ Canon EOS R6 │ 2024-12-24 18:05:30 │    12 │     16 │ jpeg    │
│ test/data/c.jpg       │ Apple   │ iPhone 11    │ 2023-05-20 14:12:45 │    16 │     12 │ jpeg    │
│ test/data/d.png       │ NULL    │ NULL         │ NULL                │    16 │      8 │ png     │
│ test/data/e.jpeg      │ NULL    │ NULL         │ NULL                │   864 │   1152 │ jpeg    │
│ test/data/no_exif.jpg │ NULL    │ NULL         │ NULL                │  1456 │    816 │ jpeg    │
└───────────────────────┴─────────┴──────────────┴─────────────────────┴───────┴────────┴─────────┘
```

`no_exif.jpg` is a web photo with its EXIF data removed. `e.jpeg` is described under
[AI labels and Content Credentials](provenance.md).

### More queries

```sql
-- Which devices took how many photos?
SELECT device, count(*) AS photos FROM read_exif('~/Pictures/**/*')
WHERE format = 'jpeg' GROUP BY device ORDER BY photos DESC;

-- Photos taken around Hanoi (a box of about 20 km)
SELECT filename, taken_at FROM read_exif('~/Pictures/**/*')
WHERE latitude BETWEEN 20.9 AND 21.1 AND longitude BETWEEN 105.7 AND 105.9;

-- Low-light shots: high ISO or a long exposure
SELECT filename, iso, f_number, lens FROM read_exif('~/Pictures/**/*')
WHERE iso >= 1600 OR exposure_time > 1.0 / 30;

-- Photos tagged with a keyword
SELECT filename, title FROM read_exif('~/Pictures/**/*') WHERE list_contains(keywords, 'sunset');

-- Read the folder once, keep the result as a table, save it as CSV
CREATE TABLE photos AS SELECT * FROM read_exif('~/Pictures/**/*');
COPY photos TO 'photos.csv' (HEADER);
```

Tips for your own photos:

- **File name patterns are case-sensitive and have no braces.** `*.jpg` misses `IMG_0001.JPG` and
  `photo.jpeg`, and `*.{jpg,jpeg}` finds nothing. Read `**/*` and filter on `format = 'jpeg'`.
- `*` also matches hidden files such as `.DS_Store`: they get `format = NULL`, so add
  `WHERE format IS NOT NULL` to keep only images.
- **iPhones save HEIC by default.** `*.jpg` misses those files; read `**/*` and filter on
  `format IN ('jpeg', 'heic')`. HEIC needs version 0.3.0. For example, the
  iPhone-style test photo:

  ```sql
  SELECT format, lens, taken_at, latitude, width, height
  FROM read_exif('test/data/metadata/heic_camera.heic');
  ```

- macOS may block the terminal from reading some folders, such as the Photos library. Allow your
  terminal app under _System Settings → Privacy & Security_.

## Files on S3 and Google Cloud Storage

`read_exif`, `parquet_image_locations` and `read_parquet_image` open files through DuckDB, so with
DuckDB's `httpfs` extension they also read `s3://` and `gs://` paths. Load it and create a secret
with your keys:

```sql
INSTALL httpfs;
LOAD httpfs;

CREATE SECRET photos_s3 (TYPE s3, KEY_ID 'my-key-id', SECRET 'my-secret', REGION 'eu-central-1');

SELECT filename, device, taken_at
FROM read_exif('s3://my-bucket/photos/**/*')
WHERE format IS NOT NULL;
```

Google Cloud Storage is read through its S3-compatible API, with
[HMAC keys](https://cloud.google.com/storage/docs/authentication/hmackeys):

```sql
CREATE SECRET photos_gcs (TYPE gcs, KEY_ID 'my-hmac-id', SECRET 'my-hmac-secret');

SELECT filename, width, height FROM read_exif('gs://my-bucket/photos/*');
```

Images inside a remote Parquet file are read the same way, here the first image of a `content` column:

```sql
CREATE TABLE places AS
SELECT * FROM parquet_image_locations('s3://my-bucket/data.parquet', 'content');

SELECT read_parquet_image(filename, codec, read_offset, read_length, raw_length, skip, size) AS content
FROM (SELECT * FROM places ORDER BY read_offset, skip LIMIT 1);
```

- `read_exif` downloads the parts of a file that hold metadata, not the whole image. `count(*)`
  only lists the files.
- Every file costs at least one request, so for a large folder keep the result in a table instead of
  querying the bucket again.
- In Python, `duckroom.read_exif()` accepts these paths, but it opens its own connection: it does not
  see a temporary secret of your connection. Create the secret once with `CREATE PERSISTENT SECRET`.
  `index()` and `dataset()` read local files only.

## `image_metadata`

`read_exif` opens files. For image bytes already in a `BLOB` (a table column, `read_blob`, a
Parquet file), use the scalar function `image_metadata(blob)`. It returns the same columns as
`read_exif` (all but `filename` and `size`) as one `STRUCT`:

```sql
CREATE TABLE images AS SELECT filename, content FROM read_blob('~/Pictures/**/*.jpg');

SELECT filename, image_metadata(content).device FROM images;

-- every field as its own column
SELECT filename, m.* FROM (SELECT filename, image_metadata(content) AS m FROM images);
```

`image_metadata(NULL)` is `NULL`, and bytes that are not an image give a `STRUCT` of `NULL`s. The
whole `BLOB` is in memory, so the 4 MB read limit of `read_exif` does not apply.

## `read_varint`

`read_varint(blob, offset)` reads one unsigned varint (LEB128, the encoding Parquet uses for page
header lengths) starting at the 0-based byte `offset` in `blob`. It returns a `UBIGINT`; bytes
before `offset` and after the varint are ignored.

```sql
SELECT read_varint('\xAC\x02'::BLOB, 0);  -- 300
```

It returns `NULL` when `blob` or `offset` is `NULL`, `offset` is negative or at or past the end of
`blob`, the bytes end before the varint does, or the value does not fit in 64 bits (more than 10
bytes, or a 10th byte above `0x01`).

`read_varint` needs version 0.3.0.

## `parquet_image_locations`

`parquet_image_locations(pattern, column)` lists where each image of a `BLOB` column lies in the
parquet files matching a path or glob. `column` is the path in the parquet schema: `content` for a
plain `BLOB` column, `image.bytes` for the image struct of Hugging Face datasets. It reads the footer
and the pages of that column once; keep the result in a table to read images again later.

| Column        | Type      | Meaning                                                 |
| ------------- | --------- | ------------------------------------------------------- |
| `filename`    | `VARCHAR` | the parquet file                                        |
| `codec`       | `VARCHAR` | the compression of the page, such as `SNAPPY` or `ZSTD` |
| `md5`         | `VARCHAR` | md5 of the image bytes, as `md5(column)` gives it       |
| `read_offset` | `BIGINT`  | where to start reading the file                         |
| `read_length` | `BIGINT`  | how many bytes to read                                  |
| `raw_length`  | `BIGINT`  | how many bytes they give after decompression            |
| `skip`        | `BIGINT`  | where the image starts in those bytes                   |
| `size`        | `BIGINT`  | length of the image                                     |

Join on `md5` to pick images by the other columns of the file, then read only those:

```sql
COPY (SELECT i AS label, repeat('image ' || i, 100)::BLOB AS content FROM range(1000) t(i))
TO 'demo.parquet';

CREATE TABLE places AS SELECT * FROM parquet_image_locations('demo.parquet', 'content');

CREATE TABLE wanted AS
SELECT md5(content) AS md5 FROM read_parquet('demo.parquet') WHERE label = 7;

SELECT read_parquet_image(filename, codec, read_offset, read_length, raw_length, skip, size) AS content
FROM places JOIN wanted USING (md5);
```

- Images with the same bytes in one file give one row. The same image in two files gives a row for each.
- `NULL` images have no row, and neither do images in pages it does not read (see the limitations).
  Compare `count(*)` with `count(DISTINCT md5(column))` to see whether some are missing.
- It does not know that a file changed later: build the table again after changing a file.
- A missing column, a column that is not a `BLOB` or lies in a list, `LZO` compression, or a damaged
  file is an error.

## `read_parquet_image`

`read_parquet_image(file, codec, read_offset, read_length, raw_length, skip, size)` reads
`read_length` bytes of `file` from `read_offset`, decompresses them with `codec`, and returns the
`size` bytes from position `skip`. `raw_length` is the length the bytes give after decompression; with
`UNCOMPRESSED` it must equal `read_length`. `read_offset`, `read_length`, `raw_length`, `skip` and
`size` are the columns of [`parquet_image_locations`](#parquet_image_locations) and of the
[Python index](../python/README.md#index) of the same names.

`codec` is the parquet compression of the column: `UNCOMPRESSED`, `SNAPPY`, `GZIP`, `BROTLI`, `LZ4`,
`LZ4_RAW` or `ZSTD`. How much is read depends on it. Snappy compresses every 64 KiB on its own, and
uncompressed bytes need no decompression, so only the part around the image is read. The other
methods write a page as one stream: the whole page is read and decompressed. Rows that follow each
other and name the same range share that work.

- `NULL` in any argument gives `NULL`.
- A negative number, another codec, a range past the end of the file, or data that is not the
  range described is an error.
- It cannot know that a file changed: if the numbers are old, an uncompressed range returns other
  bytes without an error.
- It needs version 0.3.0.

A small example that makes its own file. The image `abcabcabc` is stored as a Snappy range of 6
bytes after 4 bytes of other data:

```sql
COPY (SELECT 'JUNK\x08abc\x09\x03'::BLOB) TO 'demo.bin' (FORMAT BLOB);

SELECT read_parquet_image('demo.bin', 'SNAPPY', 4, 6, 9, 0, 9);  -- abcabcabc
SELECT read_parquet_image('demo.bin', 'SNAPPY', 4, 6, 9, 2, 3);  -- cab
```

With a real dataset, the Python index gives the numbers:

```python
import duckroom
from duckroom.connection import connect

images = duckroom.index("pet/data")
row = images.table.slice(0, 1).to_pylist()[0]  # the first image

con = connect()
blob = con.execute(
    "SELECT read_parquet_image(?, ?, ?, ?, ?, ?, ?)",
    [
        images.files[row["file"]],
        row["codec"],
        row["read_offset"],
        row["read_length"],
        row["raw_length"],
        row["skip"],
        row["size"],
    ],
).fetchall()[0][0]
assert blob == images[0]
```

## Interact with pyarrow.Table

`pyarrow.Table` can be easily transformd into DataFrame and interacted by other libraries such as **pandas** or **polar**

```python
import duckroom

photos = duckroom.read_exif("~/Pictures/**/*")

df = photos.to_pandas()                          # pandas
import polars as pl; pl_df = pl.from_arrow(photos)   # Polars
import duckdb; duckdb.sql("SELECT device, count(*) FROM photos GROUP BY device")  # SQL
```

## Limitations

- **Formats:** JPEG, PNG and HEIC. WebP, AVIF and others give `format = NULL` and `NULL` metadata.
- **HEIC:** `width` and `height` are the stored size, and `orientation` is the EXIF tag only: a
  rotation given just by the HEIF `irot` property is not reported. Compressed XMP items are skipped.
- **Fields:** the columns above only. Other EXIF tags, IPTC IIM records and other XMP properties are
  not read. A GPS position without its N/S or E/W tag gives `NULL`. XMP is searched as text: it
  expects the usual `dc:` and `rdf:` prefixes and decodes only the five XML entities such as
  `&amp;`; compressed XMP in PNG and HEIC is skipped. `taken_at_utc` needs an offset tag, so photos from
  older cameras get `NULL`.
- **Where metadata is read:** in JPEG and PNG, only before the image data (JPEG `SOS`, PNG `IDAT`)
  and within the first 4 MB of a file. Metadata after the image, such as in
  `png_exif_after_idat.png`, is not read. HEIC metadata can lie anywhere in the file: only the
  ranges that hold it are read, at most 4 MB of them (and 4 MB for C2PA). `image_metadata` has the
  whole `BLOB` and no 4 MB limit on what it reads from it.
- **`read_parquet_image` compression:** `LZO` is not supported. Only `SNAPPY` and `UNCOMPRESSED` read
  less than a whole page; with the others, one image costs one page.
- **`read_parquet_image` ranges:** it does not find the image itself. The numbers come from
  `parquet_image_locations` or from the Python index.
- **`read_parquet_image` changed files:** it keeps no size or modification time of the file. Old
  numbers on a changed file give an error or, without compression, other bytes.
- **`parquet_image_locations` pages:** it reads data pages of version 1 and version 2 with `PLAIN`
  values, and dictionary pages. pyarrow 27 and later write version 2 by default. A version 2 writer
  keeps a page as it is when compression does not shrink it (random bytes, such as JPEG data); the
  `codec` of the images in such a page is `UNCOMPRESSED`, even in a Snappy file. A Snappy page that cannot be split into 64 KiB fragments is read whole. It uses one thread and reads files one after another. A footer
  over 64 MB and an encrypted file are errors.
- **Version 0.1.0:** it lacks HEIC, `read_varint`, `read_parquet_image` and `parquet_image_locations`,
  and the newer handling of dates, of a GPS position at 0, 0, of text after a 0 byte or padded with
  tabs, and of unreadable files.
