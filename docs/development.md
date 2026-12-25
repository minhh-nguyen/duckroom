# Development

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

## Tests

SQLLogicTests in `test/sql/`, one file per group of columns or functions, using the images in `test/data/`.
`make test` does not rebuild, so build first:

```sh
GEN=ninja make
make test                                    # all tests
make test T=test/sql/read_exif_device.test   # one file
```

Temporary test files go to `/tmp/duckroom-unittest`; set `DUCKDB_TEST_TEMP_DIR_ROOT` to change that.
Every test starts with `require duckroom`. Add a `query` block with the expected output for each SQL
feature, and put new test images in `test/data/metadata/` with their source and license in its
`SOURCES.md`.

| Test                         | What it checks                                                                                                                                    |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `read_exif_files.test`       | one row per matching file, `**` subfolders, the error when nothing matches, 3,000 files on 1 and 8 threads, reading only the columns a query uses |
| `read_exif_heic.test`        | HEIC: EXIF and XMP items, image size, C2PA, metadata past 64 KB, AVIF and MP4 rejected, damaged box sizes        |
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
| `duckroom_functions.test`    | every function appears in `duckdb_functions()` with a description and one example                                                                 |
| `read_varint.test`           | `read_varint`: 1 to 10 byte numbers, the offset, and `NULL` for truncated, too long, overflowing, negative or past-the-end input                  |
| `parquet_pages.test`         | `read_parquet_image`: plain, Snappy and LZ4 ranges built byte by byte, `NULL`, wrong ranges, corrupt data, file access turned off                      |
| `parquet_image_locations.test` | every image of a written parquet file is found and read back, structs, globs, `NULL`, wrong columns, damaged files |

The Python package has its own tests; see [python/DEVELOPMENT.md](../python/DEVELOPMENT.md).

## Checks before a pull request

```sh
make format-check    # clang-format over src and test (CI uses clang-format 11); make format-fix repairs it
make tidy-check      # clang-tidy, slow, in a separate build/tidy tree
```

CI pins DuckDB `v2.0.1` and extension-ci-tools `v2.0-cyanoptera`, and runs `format;tidy`. The unit
tests also build with DuckDB `v2.0.0` on Linux (check out that tag in `duckdb/` to do it locally). New `.cpp`
files must be listed in `EXTENSION_SOURCES` in `CMakeLists.txt`. Parsers and varint helpers work on a
byte buffer only and must never read outside it: check every offset against the size.

**Layout**

| Path                         | Contents                                                                                                                       |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| `src/read_exif.cpp`          | the `read_exif` table function: globbing, threads, output rows                                                                 |
| `src/image_metadata.cpp`     | the `image_metadata` scalar function                                                                                           |
| `src/read_varint.cpp`        | the `read_varint` scalar function: reads one varint from a BLOB                                                                |
| `src/read_parquet_image.cpp` | the `read_parquet_image` scalar function: reads a byte range and cuts the image out of it                                      |
| `src/parquet_image_locations.cpp` | the `parquet_image_locations` table function: footer, pages and the place of each image |
| `src/parquet_pages.cpp`      | varints, the Thrift reader, Snappy fragments and ranges (from `duckdb/third_party/snappy`)                                                               |
| `src/page_codec.cpp`         | one class per parquet compression method, behind `PageCodec` (`src/include/page_codec.hpp`)                                    |
| `src/metadata_columns.cpp`   | the columns both functions return: names, types and SQL values                                                                 |
| `src/exif_parser.cpp`        | format detection and the walk over JPEG segments and PNG chunks                                                                |
| `src/heif_reader.cpp`        | HEIC boxes: the EXIF and XMP items, the image size and the C2PA store                                          |
| `src/tiff_reader.cpp`        | EXIF tags: camera, lens, time, GPS, exposure, flash                                                                            |
| `src/xmp_reader.cpp`         | XMP packets: source type, title, author, keywords                                                                              |
| `src/c2pa_reader.cpp`        | C2PA manifests: source type and generator                                                                                      |
| `src/duckroom_extension.cpp` | entry point; registers the functions                                                                                           |
| `test/sql/`, `test/data/`    | SQL tests and test images                                                                                                      |
| `python/`                    | the Python package, its tests and benchmark                                                                                    |
| `docs/`                      | these pages; `demo.tape` and `demo_python.py`, which record the SQL and Python videos; `UPDATING.md` (moving to a new DuckDB); `index-plan.md` |
