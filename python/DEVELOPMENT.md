# Developing the Python package

For users, see [README.md](README.md).

## Benchmark

`benchmark/benchmark.py` compares the in-memory index with querying the original parquet files
directly with DuckDB. It reports one-time index build time, metadata filtering, one random image,
a random batch and a random epoch without decoding. If no local dataset is given, it generates a
small synthetic dataset. It also saves a bar chart of the timings to `--out` (default
`benchmark.png`). See [benchmark/README.md](https://github.com/minhh-nguyen/duckroom/blob/main/python/benchmark/README.md).

```sh
PYTHONPATH=. DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  .venv/bin/python benchmark/benchmark.py
```

## Tests

From this folder, after building the extension (`make` in the repository root):

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow --with pytest \
  python -m pytest tests -q
```

One file only, for example the selection tests:

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pytest --with pyarrow --with pillow \
  python -m pytest tests/test_selection.py -x -q
```

The test files are `test_audit.py`, `test_cache.py`, `test_dataset.py`, `test_index.py`,
`test_pages.py`, `test_read_exif.py` and `test_selection.py`.
Tests that use Pet or CIFAR-10 are skipped when the dataset is not downloaded in `data/`.
