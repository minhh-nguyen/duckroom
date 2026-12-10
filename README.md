# duckroom

A DuckDB extension that lets you query image metadata with SQL, straight from a folder of files:
which camera took a photo, which program last wrote it, and whether the file says it was made
with AI or carries Content Credentials (C2PA).

```sql
SELECT filename, device FROM read_exif('~/Pictures/**/*.jpg') WHERE device = 'iPhone 11';

-- Which images in my downloads declare that they were made with AI?
SELECT filename, source_type FROM read_exif('~/Downloads/**/*')
WHERE source_type ILIKE '%trainedAlgorithmicMedia';
```

The repository is called `duckroom`; the extension itself is still named `waddle` (the name it got
from the DuckDB extension template). Both names, and the function name `read_exif`, may change.

> [!NOTE]
> This is an early, work-in-progress project. It reads JPEG and PNG files and extracts only a
> few fields. See [Limitations](#limitations).

## The `read_exif` table function

`read_exif(pattern)` takes a file path or a glob pattern (`*`, `**`, `~` all work) and returns one
row per matching file:

| Column     | Type      | Meaning                                                                                    |
| ---------- | --------- | ------------------------------------------------------------------------------------------ |
| `filename` | `VARCHAR` | path of the file, as matched by the pattern                                                |
| `device`   | `VARCHAR` | camera model from the EXIF `Model` tag (0x0110), e.g. `iPhone 11`; `NULL` if there is none |
| `size`     | `BIGINT`  | file size in bytes                                                                         |
| `format`   | `VARCHAR` | `jpeg` or `png`, detected from the file's first bytes; `NULL` for any other file           |
| `software` | `VARCHAR` | the program that wrote the file, from the EXIF `Software` tag (0x0131), e.g. `Adobe Photoshop 24.1`; `NULL` if there is none |
| `has_c2pa` | `BOOLEAN` | `true` when the file carries a C2PA manifest (Content Credentials); `NULL` for non-JPEG files, which are not checked yet |
| `source_type` | `VARCHAR` | the IPTC digital source type the file declares, e.g. `digitalCapture`, `trainedAlgorithmicMedia`; `NULL` if there is none |

The format is detected from the file's contents (its "magic bytes"), not from its name, so a text
file named `photo.jpg` gets `format = NULL`. A file that is damaged or has no metadata gives `NULL`
in that column instead of failing the query. A pattern that matches no file is an error.

### Example

With the test images in `test/data/`:

```sql
SELECT * FROM read_exif('test/data/*') ORDER BY filename;
```

```
┌───────────────────────┬──────────────┬────────┬─────────┬──────────┬──────────┬─────────────┐
│       filename        │    device    │  size  │ format  │ software │ has_c2pa │ source_type │
│        varchar        │   varchar    │ int64  │ varchar │ varchar  │ boolean  │   varchar   │
├───────────────────────┼──────────────┼────────┼─────────┼──────────┼──────────┼─────────────┤
│ test/data/a.jpg       │ iPhone 15    │    780 │ jpeg    │ NULL     │ false    │ NULL        │
│ test/data/b.jpg       │ Canon EOS R6 │    784 │ jpeg    │ NULL     │ false    │ NULL        │
│ test/data/c.jpg       │ iPhone 11    │    959 │ jpeg    │ 17.5.1   │ false    │ NULL        │
│ test/data/d.png       │ NULL         │     80 │ png     │ NULL     │ NULL     │ NULL        │
│ test/data/no_exif.jpg │ NULL         │ 178652 │ jpeg    │ NULL     │ false    │ NULL        │
└───────────────────────┴──────────────┴────────┴─────────┴──────────┴──────────┴─────────────┘
```

`no_exif.jpg` is a photo downloaded from the web, where the EXIF data was removed, so its device is
`NULL`.

## Provenance: AI labels and Content Credentials

Two standards let a file say where it came from, and `read_exif` reads both:

- **C2PA** ("Content Credentials"): a signed manifest that cameras, editors and AI image
  generators can embed. In a JPEG it sits in APP11 segments near the start of the file.
- **IPTC digital source type**: a short value such as `digitalCapture` (taken with a camera) or
  `trainedAlgorithmicMedia` (made by an AI model). It can appear inside the C2PA manifest or in
  the file's XMP metadata; the C2PA value wins when both are there.

With the files in `test/data/metadata/`:

```sql
SELECT filename, software, has_c2pa, source_type
FROM read_exif('test/data/metadata/*.jpg') ORDER BY filename;
```

```
┌─────────────────────────────────────────┬─────────────────────┬──────────┬──────────────────────────────────────┐
│                filename                 │      software       │ has_c2pa │             source_type              │
│                 varchar                 │       varchar       │ boolean  │               varchar                │
├─────────────────────────────────────────┼─────────────────────┼──────────┼──────────────────────────────────────┤
│ test/data/metadata/ai_xmp_attribute.jpg │ Image Generator 1.0 │ false    │ trainedAlgorithmicMedia              │
│ test/data/metadata/ai_xmp_element.jpg   │ NULL                │ false    │ compositeWithTrainedAlgorithmicMedia │
│ test/data/metadata/c2pa_created.jpg     │ NULL                │ true     │ algorithmicMedia                     │
│ test/data/metadata/c2pa_edited.jpg      │ NULL                │ true     │ NULL                                 │
│ test/data/metadata/late_exif.jpg        │ NULL                │ false    │ NULL                                 │
└─────────────────────────────────────────┴─────────────────────┴──────────┴──────────────────────────────────────┘
```

To find files that declare AI, match the end of the value and ignore case, because one IPTC value
is `compositeWithTrainedAlgorithmicMedia` (capital T):

```sql
SELECT filename FROM read_exif('~/Downloads/**/*') WHERE source_type ILIKE '%trainedAlgorithmicMedia';
```

> [!IMPORTANT]
> These columns report what the file **says** about itself. They are labels, not detection:
>
> - The C2PA **signature is not checked**, so a manifest could be forged or belong to another file.
> - A missing label proves nothing: metadata is easy to remove, and most images carry none.
> - `has_c2pa` is checked in JPEG files only so far; other formats get `NULL`.
> - `source_type` is found by looking for the `digitalSourceType` field in the manifest, not by
>   decoding the whole manifest. A value split across two APP11 segments is missed.

Other queries:

```sql
-- How many files of each format?
SELECT format, count(*) AS n FROM read_exif('~/Pictures/**/*') GROUP BY format;

-- Photos larger than 5 MB taken with an iPhone
SELECT filename, size FROM read_exif('~/Pictures/**/*.jpg')
WHERE device LIKE 'iPhone%' AND size > 5 * 1024 * 1024;
```

## Limitations

- **Formats:** JPEG and PNG are recognized. `device` is read only from JPEG files; PNG files almost
  never carry EXIF, so their `device` is `NULL`. WebP, HEIC and others are not supported yet.
- **Fields:** camera model, software and provenance labels only. There is no make, date, GPS, or
  image size yet.
- **Reads only the start of each file:** the first 64 KB, and more only when a metadata segment
  continues past it (large C2PA manifests often do), up to 4 MB. Metadata stored after the image
  data, such as EXIF in most PNG files, is not seen.
- Files are read one after another on a single thread.

## Building

The extension is built with DuckDB's extension template tooling.

1. Fetch the submodules (`duckdb/` and `extension-ci-tools/`), which hold DuckDB itself and the build
   scripts:

   ```sh
   git submodule update --init --recursive
   ```

2. The template's example function `waddle_openssl_version()` still links OpenSSL, which comes from
   [vcpkg](https://vcpkg.io/en/getting-started). Point the build at your vcpkg installation:

   ```sh
   export VCPKG_TOOLCHAIN_PATH=<path-to-vcpkg>/scripts/buildsystems/vcpkg.cmake
   ```

3. Build (the first build compiles all of DuckDB and takes a while; `ninja` and `ccache` make later
   builds fast):

   ```sh
   GEN=ninja make
   ```

This produces:

| File                                                     | What it is             |
| -------------------------------------------------------- | ---------------------- |
| `build/release/duckdb`                                   | the DuckDB shell       |
| `build/release/test/unittest`                            | the test runner        |
| `build/release/extension/waddle/waddle.duckdb_extension` | the loadable extension |

## Running

Start the shell built above and load the extension file. The extension is not signed, so the shell
needs `-unsigned`:

```sh
./build/release/duckdb -unsigned
```

```sql
LOAD 'build/release/extension/waddle/waddle.duckdb_extension';
SELECT * FROM read_exif('test/data/*');
```

An extension only loads into the exact DuckDB version it was built against (here the `duckdb`
submodule, DuckDB v2.0.1), so use this shell rather than a separately installed `duckdb`.

## Trying it on your own photos

1. Build once (see [Building](#building)), then start the shell **from the repository root**, so
   the relative path in `LOAD` works:

   ```sh
   cd <path-to>/duckroom
   ./build/release/duckdb -unsigned
   ```

   From any other folder, give `LOAD` the absolute path instead, for example
   `LOAD '/Users/you/duckroom/build/release/extension/waddle/waddle.duckdb_extension';`.

2. Load the extension and point `read_exif` at your folder. `~` is your home folder and `**`
   searches every subfolder:

   ```sql
   LOAD 'build/release/extension/waddle/waddle.duckdb_extension';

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

   -- Every photo taken with a given phone
   SELECT filename FROM read_exif('~/Pictures/**/*') WHERE device = 'iPhone 11';

   -- Read the folder once, keep the result as a table, then query it quickly
   CREATE TABLE photos AS SELECT * FROM read_exif('~/Pictures/**/*');
   SELECT format, count(*) FROM photos GROUP BY format;

   -- Save the result as a CSV file
   COPY photos TO 'photos.csv' (HEADER);
   ```

   To run one query without opening the shell:

   ```sh
   ./build/release/duckdb -unsigned -c "LOAD 'build/release/extension/waddle/waddle.duckdb_extension'; SELECT device, count(*) FROM read_exif('~/Pictures/**/*') WHERE format = 'jpeg' GROUP BY device;"
   ```

Things to know:

- **iPhones save HEIC by default, not JPEG.** HEIC is not supported yet, so those photos show
  `format = NULL`. Photos exported or shared as JPEG, or taken with _Settings → Camera → Formats →
  Most Compatible_, do work.
- Files that are not images (text files, videos) still get a row, with `format = NULL`.
- A pattern that matches no file at all stops the query with `No files found that match the
pattern`. Check the path.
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

| Test                        | What it checks                                            |
| --------------------------- | --------------------------------------------------------- |
| `basic_query.test`          | one row per matching file                                 |
| `read_exif_device.test`     | camera model from EXIF; `NULL` for a JPEG without EXIF    |
| `read_exif_size.test`       | file size, and filtering on it                            |
| `read_exif_format.test`     | JPEG/PNG detection; a text file named `.jpg` gives `NULL` |
| `read_exif_provenance.test` | software, C2PA and source type; metadata that starts past 64 KB |
| `read_exif_many_files.test` | 3,000 files, more than one output batch of 2,048 rows     |
| `waddle.test`               | the template's example functions                          |

Temporary test files go to `/tmp/duckroom-unittest`; set `DUCKDB_TEST_TEMP_DIR_ROOT` to change that.

## Project layout

| Path                       | Contents                                                                               |
| -------------------------- | -------------------------------------------------------------------------------------- |
| `src/read_exif.cpp`        | the `read_exif` table function: globbing, reading files, output rows                   |
| `src/exif_parser.cpp`      | format detection and the JPEG/EXIF parser; works on a byte buffer, no file or SQL code |
| `src/waddle_extension.cpp` | extension entry point; registers the functions                                         |
| `test/sql/`, `test/data/`  | SQL tests and test images                                                              |
| `docs/`                    | the original DuckDB extension template documentation                                   |

## License

MIT, as inherited from the DuckDB extension template; see [LICENSE](LICENSE).
