# duckroom

A DuckDB extension that lets you query image metadata with SQL, straight from a folder of files:
which camera and lens took a photo, with which settings, when and where, how large it is, its
title and keywords, which program last wrote it, and whether the file says it was made with AI or
carries Content Credentials (C2PA).

```sql
SELECT filename, device FROM read_exif('~/Pictures/**/*.jpg') WHERE device = 'iPhone 11';

-- Which images in my downloads declare that they were made with AI?
SELECT filename, source_type FROM read_exif('~/Downloads/**/*')
WHERE source_type ILIKE '%trainedAlgorithmicMedia';
```

![duckroom in the DuckDB shell: install from the community repository, then queries on the test images for file size, format and dimensions; camera, lens and software; capture settings; time zone and GPS; XMP title, author and keywords; C2PA and AI source labels; and image_metadata on images stored as BLOBs](docs/demo.gif)

> [!NOTE]
> This is an early, work-in-progress project. It reads JPEG and PNG files only, and the metadata
> fields listed below. See [Limitations](#limitations).

## The `read_exif` table function

`read_exif(pattern)` takes a file path or a glob pattern (`*`, `**`, `~` all work) and returns one
row per matching file:

| Column              | Type        | Meaning                                                                                                                                                                                                   |
| ------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `filename`          | `VARCHAR`   | path of the file, as matched by the pattern                                                                                                                                                               |
| `size`              | `BIGINT`    | file size in bytes                                                                                                                                                                                        |
| `brand`             | `VARCHAR`   | who made the camera, from the EXIF `Make` tag (0x010F), e.g. `Apple`, `NIKON CORPORATION`, as the file writes it; `NULL` if none                                                                          |
| `device`            | `VARCHAR`   | camera model from the EXIF `Model` tag (0x0110), e.g. `iPhone 11`; `NULL` if there is none                                                                                                                |
| `lens`              | `VARCHAR`   | the lens, from the EXIF `LensModel` tag (0xA434), e.g. `iPhone 11 back dual wide camera 4.25mm f/1.8`; `NULL` if there is none                                                                            |
| `taken_at`          | `TIMESTAMP` | when the photo was taken (EXIF `DateTimeOriginal`), else when the file was last changed (EXIF `DateTime`); camera local time, as written; `NULL` if none or not a valid time                              |
| `taken_at_utc`      | `TIMESTAMP` | `taken_at` in UTC, from its offset tag (EXIF `OffsetTimeOriginal`, or `OffsetTime` for `DateTime`), e.g. 23:30 at `+07:00` is 16:30; `NULL` without a valid offset                                        |
| `latitude`          | `DOUBLE`    | where the photo was taken, from the EXIF GPS tags, in decimal degrees: north positive, south negative; `NULL` without a valid position                                                                    |
| `longitude`         | `DOUBLE`    | the same, east positive, west negative                                                                                                                                                                    |
| `altitude`          | `DOUBLE`    | height in meters from the EXIF GPS tags, below sea level negative; `NULL` if none                                                                                                                         |
| `width`             | `INTEGER`   | image width in pixels, from the JPEG `SOF` segment or the PNG `IHDR` chunk; `NULL` if not found                                                                                                           |
| `height`            | `INTEGER`   | image height in pixels, found the same way                                                                                                                                                                |
| `orientation`       | `INTEGER`   | the EXIF `Orientation` tag (0x0112), 1 to 8: how to turn the stored image to show it upright (1 as stored, 6 turn 90° clockwise, 8 turn 90° counter-clockwise, 3 turn 180°); `NULL` if none or not 1 to 8 |
| `iso`               | `INTEGER`   | the ISO sensitivity (EXIF 0x8827), e.g. `100`; `NULL` if none                                                                                                                                             |
| `f_number`          | `DOUBLE`    | the aperture as an f-number (EXIF 0x829D), e.g. `1.8` for f/1.8; `NULL` if none                                                                                                                           |
| `exposure_time`     | `DOUBLE`    | the exposure time in seconds (EXIF 0x829A), e.g. `0.004` for 1/250 s; `NULL` if none                                                                                                                      |
| `focal_length`      | `DOUBLE`    | the focal length in millimeters (EXIF 0x920A), e.g. `4.25`; `NULL` if none                                                                                                                                |
| `focal_length_35mm` | `INTEGER`   | the same as a 35 mm film equivalent (EXIF 0xA405), e.g. `75` for a 50 mm lens on a smaller sensor; `NULL` if none                                                                                         |
| `flash`             | `BOOLEAN`   | whether the flash fired (bit 0 of EXIF `Flash`, 0x9209); `NULL` if the file does not say                                                                                                                  |
| `format`            | `VARCHAR`   | `jpeg` or `png`, detected from the file's first bytes; `NULL` for any other file                                                                                                                          |
| `software`          | `VARCHAR`   | the program that wrote the file, from the EXIF `Software` tag (0x0131), e.g. `Adobe Photoshop 24.1`; `NULL` if there is none                                                                              |
| `title`             | `VARCHAR`   | the title from XMP `dc:title`, in the default language; `NULL` if none                                                                                                                                    |
| `author`            | `VARCHAR`   | the first author from XMP `dc:creator`; `NULL` if none                                                                                                                                                    |
| `keywords`          | `VARCHAR[]` | the keywords from XMP `dc:subject`, a list such as `[lake, sunset]`; `NULL` if none                                                                                                                       |
| `has_c2pa`          | `BOOLEAN`   | `true` when the file carries a C2PA manifest (Content Credentials), not checked; `false` for a JPEG or PNG without one; `NULL` for other files                                                            |
| `source_type`       | `VARCHAR`   | the IPTC digital source type the file declares, e.g. `digitalCapture`, `trainedAlgorithmicMedia`; `NULL` if there is none                                                                                 |
| `generator`         | `VARCHAR`   | the tool that wrote the C2PA manifest, e.g. `Google C2PA Core Generator Library`; `NULL` without C2PA                                                                                                     |

The format is detected from the file's contents (its "magic bytes"), not from its name, so a text
file named `photo.jpg` gets `format = NULL`. A file that is damaged or has no metadata gives `NULL`
in that column instead of failing the query. A pattern that matches no file stops the query with
`No files found that match the pattern`.

Files are read on several threads at once (as many as DuckDB's `threads` setting allows), so rows
come out in no fixed order: add `ORDER BY` when the order matters. Only the columns a query uses
are read: `count(*)` or `SELECT filename` opens no file, `size` alone opens each file but reads
nothing from it.

### Example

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

`no_exif.jpg` is a photo downloaded from the web, where the EXIF data was removed, so its device is
`NULL`. `e.jpeg` is described under [Provenance](#provenance-ai-labels-and-content-credentials).

## Images stored in DuckDB: `image_metadata`

`read_exif` opens files. For image bytes that are already in a `BLOB` (a table column, `read_blob`,
a Parquet file), use the scalar function `image_metadata(blob)`. It returns the same metadata
columns as `read_exif` (all but `filename` and `size`), as one `STRUCT`:

```sql
CREATE TABLE images AS SELECT filename, content FROM read_blob('~/Pictures/**/*.jpg');

SELECT filename, image_metadata(content).device, image_metadata(content).taken_at FROM images;

-- every field as its own column
SELECT filename, m.* FROM (SELECT filename, image_metadata(content) AS m FROM images);
```

`image_metadata(NULL)` is `NULL`; bytes that are not an image give a `STRUCT` whose fields are all
`NULL`. The whole `BLOB` is already in memory, so the 4 MB read limit of `read_exif` does not apply.

## Provenance: AI labels and Content Credentials

Two standards let a file say where it came from, and `read_exif` reads both:

- **C2PA** ("Content Credentials"): a signed manifest that cameras, editors and AI image
  generators can embed. In a JPEG it sits in APP11 segments near the start of the file; in a PNG,
  in a `caBX` chunk.
- **IPTC digital source type**: a short value such as `digitalCapture` (taken with a camera) or
  `trainedAlgorithmicMedia` (made by an AI model). It can appear inside the C2PA manifest or in
  the file's XMP metadata; the C2PA value wins when both are there.

With the files in `test/data/metadata/`:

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

`generator` names the tool that wrote the manifest: the first `name` in the manifest's
`claim_generator_info`, or, in older manifests without it, the `claim_generator` text (which also
lists versions, e.g. `make_test_images/0.33.1 c2pa-rs/0.33.1`). The two test files above were made
with `make_test_images`, the c2pa-rs test tool.

`test/data/e.jpeg` is an image made with Google's generative AI: `read_exif` gives it
`has_c2pa = true`, `source_type = trainedAlgorithmicMedia` and `generator = Google C2PA Core
Generator Library`. Its manifest records two actions, both labeled
`trainedAlgorithmicMedia`: `c2pa.created` ("Created by Google Generative AI.") and `c2pa.edited`
("Added imperceptible SynthId watermark."). SynthID itself is a watermark hidden in the pixels;
`read_exif` only sees the manifest's note about it.

PNG files carry the same metadata in chunks: EXIF in `eXIf`, XMP in an `iTXt` chunk, and C2PA in
`caBX`. With the PNG files in `test/data/metadata/`:

```sql
SELECT filename, device, software, has_c2pa, source_type, generator
FROM read_exif('test/data/metadata/*.png') ORDER BY filename;
```

```
┌────────────────────────────────────────────┬──────────────┬──────────────┬──────────┬─────────────────────────┬──────────────────┐
│                  filename                  │    device    │   software   │ has_c2pa │       source_type       │    generator     │
│                  varchar                   │   varchar    │   varchar    │ boolean  │         varchar         │     varchar      │
├────────────────────────────────────────────┼──────────────┼──────────────┼──────────┼─────────────────────────┼──────────────────┤
│ test/data/metadata/png_c2pa.png            │ NULL         │ NULL         │ true     │ algorithmicMedia        │ make_test_images │
│ test/data/metadata/png_exif.png            │ PNG Cam      │ PNG Tool 1.0 │ false    │ NULL                    │ NULL             │
│ test/data/metadata/png_exif_after_idat.png │ NULL         │ NULL         │ false    │ NULL                    │ NULL             │
│ test/data/metadata/png_late_exif.png       │ Late PNG Cam │ NULL         │ false    │ NULL                    │ NULL             │
│ test/data/metadata/png_xmp.png             │ Prefixed Cam │ NULL         │ false    │ trainedAlgorithmicMedia │ NULL             │
│ test/data/metadata/tags_xmp.png            │ NULL         │ NULL         │ false    │ NULL                    │ NULL             │
└────────────────────────────────────────────┴──────────────┴──────────────┴──────────┴─────────────────────────┴──────────────────┘
```

`png_exif_after_idat.png` keeps its EXIF after the image data, which is not read (see
[Limitations](#limitations)).

To find files that declare AI, match the end of the value and ignore case, because one IPTC value
is `compositeWithTrainedAlgorithmicMedia` (capital T):

```sql
SELECT filename FROM read_exif('~/Downloads/**/*') WHERE source_type ILIKE '%trainedAlgorithmicMedia';

-- Which tools wrote the Content Credentials in my downloads?
SELECT generator, count(*) AS n FROM read_exif('~/Downloads/**/*') WHERE has_c2pa GROUP BY generator;
```

> [!IMPORTANT]
> These columns report what the file **says** about itself. They are labels, not detection:
>
> - The C2PA **signature is not checked**, so a manifest could be forged or belong to another file.
>   `has_c2pa = true` means a manifest is there, not that it is valid. To verify a file, use
>   [`c2patool`](https://opensource.contentauthenticity.org/docs/c2patool/).
> - A missing label proves nothing: metadata is easy to remove, and most images carry none.
> - `has_c2pa` is checked in JPEG and PNG files only so far; other formats get `NULL`.
> - `source_type` and `generator` are found by looking for their fields in the manifest, not by
>   decoding the whole manifest. A value split across two APP11 segments is missed.
> - `generator` is the tool that **wrote the manifest**, often a signing library, not necessarily
>   the AI model or app that made the picture.

## Limitations

- **Formats:** JPEG and PNG are read. WebP, HEIC and others are not recognized yet
  (`format = NULL`, every metadata column `NULL`).
- **Fields:** the columns above only. Other EXIF tags (white balance, metering, flash mode), IPTC
  IIM records and other XMP properties are not read. A GPS position without its N/S or E/W tag
  gives `NULL`, because the hemisphere is unknown. XMP is searched as text: it expects the usual
  `dc:` and `rdf:` prefixes and decodes only the five XML entities such as `&amp;`, and compressed
  XMP in PNG is skipped. `taken_at_utc` needs an offset tag (EXIF 2.31); files without one, such as
  photos from older cameras, get `NULL`.
- **Where metadata is read:** only before the image data (JPEG `SOS`, PNG `IDAT`) and within the
  first 4 MB of a file. Metadata stored after the image, such as `png_exif_after_idat.png`, is not
  read. `image_metadata` has the whole `BLOB` and no 4 MB limit.

## Building

The extension is built with DuckDB's extension template tooling.

1. Fetch the submodules (`duckdb/` and `extension-ci-tools/`), which hold DuckDB itself and the build
   scripts:

   ```sh
   git submodule update --init --recursive
   ```

2. Build (the first build compiles all of DuckDB and takes a while; `ninja` and `ccache` make later
   builds fast):

   ```sh
   GEN=ninja make
   ```

This produces:

| File                                                         | What it is             |
| ------------------------------------------------------------ | ---------------------- |
| `build/release/duckdb`                                       | the DuckDB shell       |
| `build/release/test/unittest`                                | the test runner        |
| `build/release/extension/duckroom/duckroom.duckdb_extension` | the loadable extension |

## Running

The extension is published in DuckDB's community repository. With DuckDB v2.0.1:

```sql
INSTALL duckroom FROM community;
LOAD duckroom;
```

To run a local build instead, start the shell built above and load the extension file. It is not
signed, so the shell needs `-unsigned`:

```sh
./build/release/duckdb -unsigned
```

```sql
LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension';
SELECT * FROM read_exif('test/data/*');
```

### With a DuckDB you installed yourself

An extension only loads into the exact DuckDB version it was built against: here the `duckdb`
submodule, DuckDB v2.0.1. Check your version with `duckdb --version`; it must say `v2.0.1`.

1. Build as usual (`GEN=ninja make`). The `Makefile` records the release tag of the `duckdb`
   submodule (`v2.0.1`) as the version. Without it, DuckDB records its commit hash instead, and your
   DuckDB refuses the file with _"The file was built specifically for DuckDB version
   '8d78114e90'"_. If you see that error, the submodule is not on a release tag; set the version
   yourself:

   ```sh
   OVERRIDE_GIT_DESCRIBE=v2.0.1 GEN=ninja make
   ```

2. Start DuckDB with `-unsigned`, and load the extension by its **absolute** path. On macOS an
   installed `duckdb` is a hardened program, which refuses relative paths (_"relative path not
   allowed in hardened program"_):

   ```sh
   duckdb -unsigned
   ```

   ```sql
   LOAD '/Users/you/duckroom/build/release/extension/duckroom/duckroom.duckdb_extension';
   SELECT * FROM read_exif('/Users/you/Pictures/**/*') WHERE has_c2pa;
   ```

If you forget `LOAD`, DuckDB answers _"Table Function with name read_exif does not exist!"_.

## Trying it on your own photos

1. Start DuckDB and `LOAD` the extension as in [Running](#running).

2. Point `read_exif` at your folder. `~` is your home folder and `**` searches every subfolder:

   ```sql
   SELECT filename, device, size
   FROM read_exif('~/Pictures/**/*')
   WHERE format = 'jpeg'
   ORDER BY filename;
   ```

   Reading `**/*` and filtering on `format` is the safest way to find every JPEG, because file
   name patterns have two traps:

   - **They are case-sensitive.** `*.jpg` does not match `IMG_0001.JPG` (cameras and iPhones
     often use upper case), nor `photo.jpeg`.
   - **Braces are not supported.** `*.{jpg,jpeg}` finds no files.

3. Some useful queries:

   ```sql
   -- Which devices took how many photos?
   SELECT device, count(*) AS photos
   FROM read_exif('~/Pictures/**/*')
   WHERE format = 'jpeg'
   GROUP BY device
   ORDER BY photos DESC;

   -- Photos taken around Hanoi (a box of about 20 km)
   SELECT filename, taken_at FROM read_exif('~/Pictures/**/*')
   WHERE latitude BETWEEN 20.9 AND 21.1 AND longitude BETWEEN 105.7 AND 105.9;

   -- Low-light shots: high ISO or a long exposure
   SELECT filename, iso, '1/' || round(1 / exposure_time)::INTEGER AS shutter, f_number, lens
   FROM read_exif('~/Pictures/**/*') WHERE iso >= 1600 OR exposure_time > 1.0 / 30;

   -- Photos from several time zones, in the order they were taken
   SELECT filename, taken_at, taken_at_utc FROM read_exif('~/Pictures/**/*')
   WHERE taken_at_utc IS NOT NULL ORDER BY taken_at_utc;

   -- Wide-angle shots with the flash on
   SELECT filename, focal_length_35mm FROM read_exif('~/Pictures/**/*') WHERE focal_length_35mm < 28 AND flash;

   -- Photos tagged with a keyword
   SELECT filename, title FROM read_exif('~/Pictures/**/*') WHERE list_contains(keywords, 'sunset');

   -- Photos taken in 2024, by month
   SELECT month(taken_at) AS month, count(*) FROM read_exif('~/Pictures/**/*')
   WHERE year(taken_at) = 2024 GROUP BY month ORDER BY month;

   -- Photos larger than 5 MB taken with an iPhone
   SELECT filename, size FROM read_exif('~/Pictures/**/*')
   WHERE device LIKE 'iPhone%' AND size > 5 * 1024 * 1024;

   -- Read the folder once, keep the result as a table, then query it quickly
   CREATE TABLE photos AS SELECT * FROM read_exif('~/Pictures/**/*');
   SELECT format, count(*) FROM photos GROUP BY format;

   -- Save the result as a CSV file
   COPY photos TO 'photos.csv' (HEADER);
   ```

   To run one query without opening the shell:

   ```sh
   ./build/release/duckdb -unsigned -c "LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension'; SELECT device, count(*) FROM read_exif('~/Pictures/**/*') WHERE format = 'jpeg' GROUP BY device;"
   ```

Things to know:

- **iPhones save HEIC by default, not JPEG.** HEIC is not supported yet, so those photos show
  `format = NULL`. Photos exported or shared as JPEG, or taken with _Settings → Camera → Formats →
  Most Compatible_, do work.
- `*` also matches hidden files, such as the `.DS_Store` file that macOS Finder writes into every
  folder it opens. They get a row with `format = NULL`; add `WHERE format IS NOT NULL` to keep
  only images.
- macOS may block the terminal from reading some folders, such as the Photos library. If you get
  a permission error, allow your terminal app under _System Settings → Privacy & Security_.

## Tests

Tests are [SQLLogicTests](https://duckdb.org/docs/stable/dev/sqllogictest/intro) in `test/sql/`,
using the images in `test/data/`. `make test` does not rebuild, so build first:

```sh
GEN=ninja make
make test
```

Run a single test file:

```sh
make test T=test/sql/read_exif_device.test
```

| Test                         | What it checks                                                                                                                                    |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `read_exif_files.test`       | one row per matching file, `**` subfolders, the error when nothing matches, 3,000 files on 1 and 8 threads, reading only the columns a query uses |
| `read_exif_format.test`      | JPEG/PNG detection from the first bytes; a text file named `.jpg` gets `NULL` in every column                                                     |
| `read_exif_size.test`        | file size, and filtering on it                                                                                                                    |
| `read_exif_brand.test`       | the EXIF Make tag, and filtering by maker                                                                                                         |
| `read_exif_device.test`      | camera model from JPEG and PNG EXIF, including EXIF past 64 KB; EXIF after PNG image data is not read                                             |
| `read_exif_taken_at.test`    | capture time over change time, an unset camera clock gives `NULL`, comparing and grouping by time, `taken_at_utc` from the matching offset tag    |
| `read_exif_location.test`    | GPS position in decimal degrees, south and west negative, and altitude; no fix or no hemisphere gives `NULL`                                      |
| `read_exif_camera.test`      | lens, orientation, ISO, f-number, exposure time, focal length and flash; values outside the standard give `NULL`                                  |
| `read_exif_xmp.test`         | title, author and keywords from XMP in JPEG and PNG, with `&amp;` and a title in two languages                                                    |
| `image_metadata.test`        | `image_metadata` on stored BLOBs, and that it equals `read_exif` for every test file                                                              |
| `read_exif_dimensions.test`  | width and height from JPEG SOF and PNG IHDR, including a SOF segment that starts at exactly 64 KB                                                 |
| `read_exif_software.test`    | the EXIF Software tag in JPEG and PNG                                                                                                             |
| `read_exif_c2pa.test`        | `has_c2pa` and `generator` for JPEG (APP11) and PNG (`caBX`), including a real Google AI image                                                    |
| `read_exif_source_type.test` | source type from C2PA and from XMP (JPEG and PNG), and finding files labeled as AI with `ILIKE`                                                   |

Temporary test files go to `/tmp/duckroom-unittest`; set `DUCKDB_TEST_TEMP_DIR_ROOT` to change that.

## Project layout

| Path                         | Contents                                                                                         |
| ---------------------------- | ------------------------------------------------------------------------------------------------ |
| `src/read_exif.cpp`          | the `read_exif` table function: globbing, reading files on several threads, output rows          |
| `src/image_metadata.cpp`     | the `image_metadata` scalar function, for images stored as BLOBs                                 |
| `src/metadata_columns.cpp`   | the metadata columns both functions return: names, types and SQL values, such as the time in UTC |
| `src/exif_parser.cpp`        | format detection, and the walk over JPEG segments and PNG chunks; no file or SQL code            |
| `src/tiff_reader.cpp`        | EXIF tags in a TIFF block: camera, lens, time and its offset, GPS, exposure, flash               |
| `src/xmp_reader.cpp`         | XMP packets: source type, title, author, keywords                                                |
| `src/c2pa_reader.cpp`        | C2PA manifests (Content Credentials): source type and generator                                  |
| `src/duckroom_extension.cpp` | extension entry point; registers the functions                                                   |
| `test/sql/`, `test/data/`    | SQL tests and test images                                                                        |
| `docs/`                      | `demo.tape` and the `demo.gif` it records; `UPDATING.md`, how to move to a new DuckDB            |

## License

MIT, as inherited from the DuckDB extension template; see [LICENSE](LICENSE).
