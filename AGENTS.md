# AGENTS.md

DuckDB C++ extension. Repo is `duckroom`; the built extension is still named `waddle`.
Target feature: query image metadata from SQL, e.g.
`SELECT * FROM read_exif('~/Pictures/**/*.jpg') WHERE camera = 'iPhone 15';`

## Setup

- Submodules `duckdb/` and `extension-ci-tools/` are required and may be empty: run
  `git submodule update --init --recursive` (or `make pull`) before building.
- `.clang-format`, `.clang-tidy`, `.editorconfig` are symlinks into `duckdb/`, so they only
  resolve after submodule init.
- OpenSSL is pulled via vcpkg. Export `VCPKG_TOOLCHAIN_PATH=<vcpkg>/scripts/buildsystems/vcpkg.cmake`
  before configuring. When changing dependencies, update both `vcpkg.json` and
  `CMakeLists.txt` (`find_package` + `target_link_libraries`).

## Commands

- Build: `make` (release) or `GEN=ninja make` for fast incremental rebuilds.
- Artifacts: `build/release/duckdb`, `build/release/test/unittest`,
  `build/release/extension/waddle/waddle.duckdb_extension`.
- Interactive check: `./build/release/duckdb` (extension preloaded).
- Tests: `make test` runs `test/*`; it does **not** build first, so run `make` beforehand.
- Single test: `make test T=test/sql/waddle.test`.
- Format: `make format-check` / `make format-fix` (clang-format over `src test`).
- Tidy: `make tidy-check` (slow; configures a separate `build/tidy` tree).
- CI pins DuckDB `v2.0.1` and extension-ci-tools `v2.0-cyanoptera`, and runs `format;tidy`.

## Conventions

- C++17, DuckDB style: tabs, `namespace duckdb`, clang-format from the `duckdb` submodule.
  Register new SQL functions in `LoadInternal`; keep the entry macro name consistent with the
  extension name.
- Implement `read_exif` as a DuckDB table function (so globs and column projection work), not a
  scalar function; add its registration alongside the existing ones.
- Python: annotate every function signature with types and keep it black-formatted. CI's format
  job installs `black==24.*`.
- CI uses clang-format 11; a newer local clang-format may produce different diffs.
- Tests are SQLLogicTests in `test/sql/*.test`. Include `require waddle` before testing extension
  behavior, and add a `query` block with expected output for each SQL feature.

## Updating DuckDB

- Keep the `duckdb` submodule tag, the `extension-ci-tools` branch, and the `duckdb_version` /
  `ci_tools_version` inputs in `MainDistributionPipeline.yml` in sync (see `docs/UPDATING.md`).
- The DuckDB C++ extension API is not stable across versions; expect compile fixes after a bump.
