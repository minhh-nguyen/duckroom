# duckroom

A DuckDB extension that reads image metadata with SQL, straight from a folder of files: camera and
lens, capture settings, time and place, size, title and keywords, the program that wrote the file,
and whether the file says it was made with AI or carries Content Credentials (C2PA).

```sql
SELECT filename, device FROM read_exif('~/Pictures/**/*.jpg') WHERE device = 'iPhone 11';

-- Which images in my downloads declare that they were made with AI?
SELECT filename, source_type FROM read_exif('~/Downloads/**/*')
WHERE source_type ILIKE '%trainedAlgorithmicMedia';
```

![duckroom in the DuckDB shell: install from the community repository, then queries on the test images for file size, format and dimensions; camera, lens and software; capture settings; time zone and GPS; XMP title, author and keywords; C2PA and AI source labels; and image_metadata on images stored as BLOBs](docs/demo.gif)

> [!NOTE]
> Early, work-in-progress project. It reads JPEG and PNG files and the fields listed below. See
> [Limitations](#limitations).

## Install

The extension is in DuckDB's community repository. It needs DuckDB v2.0.1:

```sql
INSTALL duckroom FROM community;
LOAD duckroom;
```

To build it yourself, see [Development](#development).

## `read_exif`

`read_exif(pattern)` takes a file path or a glob (`*`, `**`, `~`) and returns one row per file.

| Column              | Type        | Meaning                                                                                                                   |
| ------------------- | ----------- | ------------------------------------------------------------------------------------------------------------------------- |
| `filename`          | `VARCHAR`   | path of the file, as matched                                                                                              |
| `size`              | `BIGINT`    | file size in bytes                                                                                                        |
| `format`            | `VARCHAR`   | `jpeg` or `png`, detected from the first bytes; `NULL` for any other file                                                 |
| `width`, `height`   | `INTEGER`   | pixels, from the JPEG `SOF` segment or the PNG `IHDR` chunk                                                               |
| `orientation`       | `INTEGER`   | EXIF `Orientation`, 1 to 8 (1 as stored, 6 turn 90° clockwise, 8 counter-clockwise, 3 turn 180°)                          |
| `brand`             | `VARCHAR`   | camera maker, EXIF `Make`, e.g. `Apple`                                                                                   |
| `device`            | `VARCHAR`   | camera model, EXIF `Model`, e.g. `iPhone 11`                                                                              |
| `lens`              | `VARCHAR`   | EXIF `LensModel`                                                                                                          |
| `software`          | `VARCHAR`   | the program that wrote the file, EXIF `Software`                                                                          |
| `taken_at`          | `TIMESTAMP` | `DateTimeOriginal`, else `DateTime`; camera local time as written                                                         |
| `taken_at_utc`      | `TIMESTAMP` | `taken_at` in UTC, from the offset tag (EXIF 2.31); `NULL` without a valid offset                                         |
| `latitude`          | `DOUBLE`    | EXIF GPS, decimal degrees (north and east positive); `NULL` without a valid position                                      |
| `longitude`         | `DOUBLE`    | the same                                                                                                                  |
| `altitude`          | `DOUBLE`    | meters, below sea level negative                                                                                          |
| `iso`               | `INTEGER`   | ISO sensitivity                                                                                                           |
| `f_number`          | `DOUBLE`    | aperture, e.g. `1.8` for f/1.8                                                                                            |
| `exposure_time`     | `DOUBLE`    | seconds, e.g. `0.004` for 1/250 s                                                                                         |
| `focal_length`      | `DOUBLE`    | millimeters                                                                                                               |
| `focal_length_35mm` | `INTEGER`   | the 35 mm film equivalent                                                                                                 |
| `flash`             | `BOOLEAN`   | whether the flash fired                                                                                                   |
| `title`             | `VARCHAR`   | XMP `dc:title`, default language                                                                                          |
| `author`            | `VARCHAR`   | first XMP `dc:creator`                                                                                                    |
| `keywords`          | `VARCHAR[]` | XMP `dc:subject`, e.g. `[lake, sunset]`                                                                                   |
| `has_c2pa`          | `BOOLEAN`   | the file carries a C2PA manifest (not verified); `false` for a JPEG or PNG without one; `NULL` for other files            |
| `source_type`       | `VARCHAR`   | the IPTC digital source type the file declares, e.g. `digitalCapture`, `trainedAlgorithmicMedia`                          |
| `generator`         | `VARCHAR`   | the tool that wrote the C2PA manifest, e.g. `Google C2PA Core Generator Library`                                          |

A column is `NULL` when the file does not have the field or its value is outside the standard (for example an `orientation` not in 1 to 8).

- The format comes from the file's contents, not its name: a text file named `photo.jpg` gets
  `format = NULL`. A damaged file or one without metadata gives `NULL`, not an error.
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
[AI labels and Content Credentials](#ai-labels-and-content-credentials).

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
- **iPhones save HEIC by default.** HEIC is not supported yet (`format = NULL`). Photos exported as
  JPEG, or taken with _Settings → Camera → Formats → Most Compatible_, work.
- macOS may block the terminal from reading some folders, such as the Photos library. Allow your
  terminal app under _System Settings → Privacy & Security_.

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

## AI labels and Content Credentials

Two standards let a file say where it came from. `read_exif` reads both:

- **C2PA** ("Content Credentials"): a signed manifest that cameras, editors and AI image generators
  can embed (JPEG: APP11 segments; PNG: a `caBX` chunk).
- **IPTC digital source type**: a short value such as `digitalCapture` or `trainedAlgorithmicMedia`
  (made by an AI model), in the C2PA manifest or in XMP. The C2PA value wins when both are there.

```sql
SELECT filename, software, has_c2pa, source_type, generator
FROM read_exif('test/data/metadata/*.jpg') WHERE has_c2pa OR source_type IS NOT NULL
ORDER BY filename;
```

```
┌─────────────────────────────────────────┬─────────────────────┬──────────┬──────────────────────────────────────┬──────────────────┐
│                filename                 │      software       │ has_c2pa │             source_type              │    generator     │
│                 varchar                 │       varchar       │ boolean  │               varchar                │     varchar      │
├─────────────────────────────────────────┼─────────────────────┼──────────┼──────────────────────────────────────┼──────────────────┤
│ test/data/metadata/ai_xmp_attribute.jpg │ Image Generator 1.0 │ false    │ trainedAlgorithmicMedia              │ NULL             │
│ test/data/metadata/ai_xmp_element.jpg   │ NULL                │ false    │ compositeWithTrainedAlgorithmicMedia │ NULL             │
│ test/data/metadata/c2pa_created.jpg     │ NULL                │ true     │ algorithmicMedia                     │ make_test_images │
│ test/data/metadata/c2pa_edited.jpg      │ NULL                │ true     │ NULL                                 │ make_test_images │
└─────────────────────────────────────────┴─────────────────────┴──────────┴──────────────────────────────────────┴──────────────────┘
```

`generator` is the first `name` in the manifest's `claim_generator_info`, or, in older manifests,
the `claim_generator` text (which also lists versions). `test/data/e.jpeg` was made with Google's
generative AI: it has `has_c2pa = true`, `source_type = trainedAlgorithmicMedia` and `generator =
Google C2PA Core Generator Library`. Its manifest also notes a SynthID watermark; the watermark is
hidden in the pixels, and `read_exif` sees only that note.

Match the end of `source_type` and ignore case, because one IPTC value is
`compositeWithTrainedAlgorithmicMedia`:

```sql
SELECT generator, count(*) AS n FROM read_exif('~/Downloads/**/*') WHERE has_c2pa GROUP BY generator;
```

> [!IMPORTANT]
> These columns report what the file **says** about itself. They are labels, not detection.
>
> - The C2PA **signature is not checked**: a manifest could be forged or belong to another file.
>   `has_c2pa = true` means a manifest is there, not that it is valid. To verify a file, use
>   [`c2patool`](https://opensource.contentauthenticity.org/docs/c2patool/).
> - A missing label proves nothing: metadata is easy to remove, and most images carry none.
> - `source_type` and `generator` are found by looking for their fields in the manifest, not by
>   decoding all of it. A value split across two APP11 segments is missed.
> - `generator` is the tool that **wrote the manifest**, often a signing library, not necessarily
>   the model or app that made the picture.

## Python package: image datasets in Parquet

The folder [`python/`](python/README.md) holds a Python package for image datasets stored as
Parquet, such as those on the Hugging Face Hub. `index()` writes one small file that says what each
image is and where it lies. With it you can filter, remove exact duplicates and read single images
from the original files, without a second copy of the dataset:

```python
import duckroom

duckroom.index("pet/data", out="pet.index.parquet")  # once
images = duckroom.open("pet.index.parquet")
train = images.filter(min_width=256, min_height=256).drop_duplicates()
dogs = images.filter(label="basset_hound")  # a class name or its number
wide = images.where("width > 2 * height")   # SQL on the index columns
chosen = train.sample(100, seed=0)          # the same images for the same seed
batch = chosen.fetch([0, 5, 9])             # bytes of several images, read from the original files
photos = duckroom.dataset(train)            # (PIL image, label) pairs for a PyTorch DataLoader
```

![duckroom in Python on the Oxford-IIIT Pet dataset: index() writes the index file, open() and filter() choose the images by size, class name or a SQL condition, drop_duplicates() removes exact copies, sample() picks random images, fetch() reads several images at once, and dataset() gives a PIL image with its label](docs/demo-python.gif)

The package is not on PyPI yet.

## Limitations

- **Formats:** JPEG and PNG. WebP, HEIC and others give `format = NULL` and `NULL` metadata.
- **Fields:** the columns above only. Other EXIF tags, IPTC IIM records and other XMP properties are
  not read. A GPS position without its N/S or E/W tag gives `NULL`. XMP is searched as text: it
  expects the usual `dc:` and `rdf:` prefixes and decodes only the five XML entities such as
  `&amp;`; compressed XMP in PNG is skipped. `taken_at_utc` needs an offset tag, so photos from
  older cameras get `NULL`.
- **Where metadata is read:** only before the image data (JPEG `SOS`, PNG `IDAT`) and within the
  first 4 MB of a file. Metadata after the image, such as in `png_exif_after_idat.png`, is not
  read. `image_metadata` has the whole `BLOB` and no 4 MB limit.

## Development

Build with DuckDB's extension template tooling. The first build compiles all of DuckDB and takes a
while; `ninja` and `ccache` make later builds fast:

```sh
git submodule update --init --recursive   # duckdb/ and extension-ci-tools/
GEN=ninja make
```

| Artifact                                                     | What it is             |
| ------------------------------------------------------------ | ---------------------- |
| `build/release/duckdb`                                       | the DuckDB shell       |
| `build/release/test/unittest`                                | the test runner        |
| `build/release/extension/duckroom/duckroom.duckdb_extension` | the loadable extension |

**Run a local build.** It is not signed, so start the shell with `-unsigned`:

```sh
./build/release/duckdb -unsigned
```

```sql
LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension';
SELECT * FROM read_exif('test/data/*');
```

**Use it in a DuckDB you installed yourself.** An extension loads only into the exact DuckDB version
it was built for (here v2.0.1; check with `duckdb --version`).

- The `Makefile` records the release tag of the `duckdb` submodule as the version. If your DuckDB
  refuses the file with _"The file was built specifically for DuckDB version '8d78114e90'"_, the
  submodule is not on a release tag: build with `OVERRIDE_GIT_DESCRIBE=v2.0.1 GEN=ninja make`.
- Load it by its **absolute** path: an installed `duckdb` on macOS is a hardened program and refuses
  relative paths.
- If you forget `LOAD`, DuckDB answers _"Table Function with name read_exif does not exist!"_.

**Tests** are [SQLLogicTests](https://duckdb.org/docs/stable/dev/sqllogictest/intro) in `test/sql/`
(one file per group of columns), using the images in `test/data/`. `make test` does not rebuild, so
build first:

```sh
GEN=ninja make
make test                                    # all tests
make test T=test/sql/read_exif_device.test   # one file
```

Temporary test files go to `/tmp/duckroom-unittest`; set `DUCKDB_TEST_TEMP_DIR_ROOT` to change that.

**Layout**

| Path                         | Contents                                                                                      |
| ---------------------------- | --------------------------------------------------------------------------------------------- |
| `src/read_exif.cpp`          | the `read_exif` table function: globbing, threads, output rows                                |
| `src/image_metadata.cpp`     | the `image_metadata` scalar function                                                          |
| `src/metadata_columns.cpp`   | the columns both functions return: names, types and SQL values                                |
| `src/exif_parser.cpp`        | format detection and the walk over JPEG segments and PNG chunks                               |
| `src/tiff_reader.cpp`        | EXIF tags: camera, lens, time, GPS, exposure, flash                                           |
| `src/xmp_reader.cpp`         | XMP packets: source type, title, author, keywords                                             |
| `src/c2pa_reader.cpp`        | C2PA manifests: source type and generator                                                     |
| `src/duckroom_extension.cpp` | entry point; registers the functions                                                          |
| `test/sql/`, `test/data/`    | SQL tests and test images                                                                     |
| `python/`                    | the Python package, its tests and its benchmarks                                              |
| `docs/`                      | `demo.tape`, `demo-python.tape` and the GIFs they record; `UPDATING.md` (moving to a new DuckDB) |

## License

MIT, as inherited from the DuckDB extension template; see [LICENSE](LICENSE).
