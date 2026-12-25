# AGENTS.md

DuckDB C++ extension `duckroom`: query image metadata (EXIF, XMP, C2PA) from SQL with the table
function `read_exif(glob)` and the scalar functions `image_metadata(blob)` and
`read_varint(blob, offset)`, e.g.
`SELECT * FROM read_exif('~/Pictures/**/*.jpg') WHERE device = 'iPhone 15';`
README.md is the entry page; `docs/reference.md` lists the columns and the limitations, and
`docs/development.md` the build, the tests and the source files.

## Setup

- Submodules `duckdb/` and `extension-ci-tools/` are required and may be empty: run
  `git submodule update --init --recursive` (or `make pull`) before building.
- `.clang-format`, `.clang-tidy`, `.editorconfig` are symlinks into `duckdb/`, so they only
  resolve after submodule init.
- There are no vcpkg dependencies (`vcpkg.json` lists none). If you add one, export
  `VCPKG_TOOLCHAIN_PATH=<vcpkg>/scripts/buildsystems/vcpkg.cmake` before configuring, and update both
  `vcpkg.json` and `CMakeLists.txt` (`find_package` + `target_link_libraries`).
- A local `vcpkg/` checkout is ignored by git. Never commit it: as a nested repository it becomes a
  submodule entry without a URL, and CI checkout fails.
- New `.cpp` files must be added to `EXTENSION_SOURCES` in `CMakeLists.txt`.

## Commands

- Build: `make` (release) or `GEN=ninja make` for fast incremental rebuilds.
- Artifacts: `build/release/duckdb`, `build/release/test/unittest`,
  `build/release/extension/duckroom/duckroom.duckdb_extension`.
- Interactive check: `./build/release/duckdb -unsigned`, then
  `LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension';` (it is not preloaded).
- Tests: `make test` runs `test/*`; it does **not** build first, so run `make` beforehand.
- Single test: `make test T=test/sql/read_exif_files.test`.
- Format: `make format-check` / `make format-fix` (clang-format over `src test`).
- Tidy: `make tidy-check` (slow; configures a separate `build/tidy` tree).
- CI pins DuckDB `v2.0.1` and extension-ci-tools `v2.0-cyanoptera`, and runs `format;tidy`.
  `UnitTests.yml` also builds and tests with DuckDB `v2.0.0`, so do not use an API that is only in 2.0.1.

## Conventions

- C++17, DuckDB style: tabs, `namespace duckdb`, clang-format from the `duckdb` submodule.
  Register new SQL functions in `LoadInternal`; keep the entry macro name consistent with the
  extension name.
- `read_exif` is a table function (globs, several threads); `image_metadata` is a scalar function
  over a BLOB. Both return the columns of `MetadataColumns()` in `src/metadata_columns.cpp`: add a
  new field there, in `MetadataValues`, and in `ImageMetadata` (`src/include/exif_parser.hpp`).
  `read_exif` uses projection pushdown: `output.data[i]` is column `column_ids[i]`, not column `i`,
  so fill columns through that list.
- `read_varint(blob, offset)` is a scalar function over a BLOB and a 0-based `BIGINT` offset; it
  returns `UBIGINT` or `NULL` for an out-of-range offset or invalid varint. `ReadVarint` and
  `ZigzagDecode` live in `src/parquet_pages.cpp`.
- `parquet_image_locations(pattern, column)` gives the arguments of `read_parquet_image`. It does what
  `python/duckroom/pages.py` does: change both together (`python/tests/test_locations.py` compares them). C++ also reads compressions
  other than Snappy. A new compression method is a `PageCodec` subclass in `src/page_codec.cpp`.
- The parsers (`src/exif_parser.cpp`, `tiff_reader.cpp`, `xmp_reader.cpp`, `c2pa_reader.cpp`, `heif_reader.cpp`) and
  the varint helpers work on a byte buffer only and must never read outside it: check every offset
  against the size.
- Python: annotate every function signature with types and keep it black-formatted. CI's format
  job installs `black==24.*`.
- CI uses clang-format 11; a newer local clang-format may produce different diffs.
- Tests are SQLLogicTests in `test/sql/*.test`. Include `require duckroom` before testing extension
  behavior, and add a `query` block with expected output for each SQL feature. New test images go in
  `test/data/metadata/` with their source and license in its `SOURCES.md`; scripts that generate
  them stay out of the repository.
- **Python**: Python convention follows `basedpyright` with strict rule. So that all variables and functions have type annotation. Type `Any` is not allowed

## Updating DuckDB

- Keep the `duckdb` submodule tag, the `extension-ci-tools` branch, and the `duckdb_version` /
  `ci_tools_version` inputs in `MainDistributionPipeline.yml` in sync (see `docs/UPDATING.md`).
- The DuckDB C++ extension API is not stable across versions; expect compile fixes after a bump.
