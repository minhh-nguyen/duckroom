# Benchmark: in-memory index vs direct DuckDB

This small script compares the two ways to use `duckroom` on a parquet image dataset:

- **With index**: `duckroom.index(path)` scans the original files once and builds an in-memory
  `Selection` (an Arrow table with metadata and image byte locations). Filtering and reading images
  then use that table.
- **Without index**: DuckDB runs SQL on `read_parquet()` directly. Filtering calls
  `image_metadata()` on every image, and reading an image scans/decompresses its parquet page.

The script checks that both paths return the same filtered ids and the same image bytes before
printing the timings. Image decoding is not included; it is the same for both paths. It also
times the cache hit of a repeated `index()` call for the same path and options against the first
build, and reads random single images, random batches and a random epoch.

## Run it

From `python/`, with the extension built (or installed):

```sh
PYTHONPATH=. DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  .venv/bin/python benchmark/benchmark.py
```

With no dataset argument, the script uses the first downloaded dataset in `python/data/`
(`timm_oxford-iiit-pet`, `uoft-cs_cifar10`, or `ILSVRC_imagenet-1k`). If none is present, it
generates a small synthetic parquet dataset in a temporary folder so the script still runs.

Pass a parquet file or folder to benchmark another dataset:

```sh
PYTHONPATH=. DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  .venv/bin/python benchmark/benchmark.py data/timm_oxford-iiit-pet
```

Options: `--rows`, `--batch-size`, `--repeats`, `--single-reads`, `--batches` and `--out`. Run
`benchmark.py --help` for the defaults.

After printing the table, the script saves a horizontal bar chart of the timings, on a log scale,
to `--out` (default `benchmark.png` in the current folder). The one-time index build time is in the
chart title.
