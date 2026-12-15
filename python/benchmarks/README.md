# Benchmarks

Compare the layouts of a parquet image dataset on this machine: the original files, the output of
`optimize()` (with and without its page index), the small index file `duckroom.index()` writes, and
an ML baseline. Times are local reads with the files in the OS page cache. Bytes and requests are
counted by an HTTP server on this machine: they show what DuckDB asks for, not how fast a network is.

## Run

From the python folder, with the extension built (`make` in the repository root):

```sh
benchmarks/run_all.sh
```

It runs three datasets **one after the other, never in parallel** (each run uses every core, and two
at once disturb each other's times): beans, timm_oxford-iiit-pet and uoft-cs_cifar10. Each runs 10
times with the default layouts. It writes `benchmarks/results/<name>/` with `comparison.csv` (median, min, max),
`raw.csv` (every run), `environment.csv` (machine, versions, extension, thresholds, layouts,
skipped workloads) and `report.png`. Allow about two hours. One dataset only:
`benchmarks/run_all.sh cifar10-local`.

The datasets must already be in `data/` (not committed). The script stops if the extension is
missing. `DUCKROOM_EXTENSION` picks the build; `environment.csv` records which one was used.

Run one file directly, for example the `index` layout:

```sh
PYTHONPATH=. uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow --with numpy \
  python benchmarks/local_benchmark.py "data/timm_oxford-iiit-pet/train-*.parquet" \
  --image image.bytes --label label --layouts original,index --reps 5 --out my-results
```

Options:

- `--layouts`: comma list from `original`, `optimized`, `index`. The default is all three.
  `original` is required.
- `--skip`: comma list of workload names to leave out, for example
  `--skip random_epoch_read_decode_resize`.
- `--reps`: repeats of each workload (default 10).
- `--image`, `--label`: column names, e.g. `img.bytes` and `label` for CIFAR-10 (defaults
  `image.bytes` and `labels`).
- `--row-group-size`: rows per row group written by `optimize()`; 0 (default) lets `optimize()`
  choose.

`plot_benchmark.py <results-folder>` draws `report.png` from whatever layouts are in
`comparison.csv`.

## Layouts

| Layout                      | What it reads                                                                                                              |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| `original`                  | The original parquet files                                                                                                 |
| `optimize()`                | Files written by `optimize()`: one page per image, page index                                                              |
| `optimize()`, no page index | The same files written again without the page index                                                                        |
| `index`                     | The index file from `duckroom.index()`; images come from the original files through DuckDB (the slow path in this version) |
| `ml`                        | ML baseline: PyArrow + Pillow in one Python process; image bytes and labels are loaded once into RAM, then read from memory |

For the `index` layout, HTTP fetch workloads are skipped because the index reads local files only,
and `sequential_read_all_images` reads the original files. `run_index` times how long `index()`
takes to write the index file, like `run_optimize` does for `optimize()`.

The `ml` baseline runs only when the source files fit in half the RAM. It records `run_ml_load`
(reading the parquet files with PyArrow and materializing image bytes in Python lists) and the same
workloads as the other layouts, using Pillow and Python loops instead of DuckDB. Its rows use
`threads=1` because it is one Python process. HTTP workloads are not measured for `ml`, and its
lookup workloads (`fetch_1_image`, `fetch_100_ids`) are list indexing, not reads from storage.

## What is measured

The SQL baseline is the same SQL on the original parquet files, which is what a user does with
DuckDB without `optimize()` or `index()`. The `ml` baseline uses PyArrow + Pillow instead. Thresholds
come from the data, so every dataset gets the same kind of workload: "size >= median" keeps half of
the images, whatever the dataset. The layouts must return identical answers, or the run stops.

| Workflow           | Workload                                                                             |
| ------------------ | ------------------------------------------------------------------------------------ |
| Clean the data     | count images with `size` >= median; also `width` >= median when widths differ        |
| Filter, then train | filter by size, then read the kept images in random order                            |
| Few-shot subset    | 32 random images of the most common class                                            |
| Error analysis     | fetch 100 given ids                                                                  |
| Find duplicates    | images whose md5 appears more than once                                              |
| Dataset statistics | images per format and size                                                           |
| Training           | random epoch (read only, and with decode + resize), read all in order, fetch 1 image |
| Labels             | count per label                                                                      |
| Alternative        | read the dataset into memory once, then copy the kept images per epoch               |

The HTTP server keeps a copy of every layout's files in memory to serve them. So HTTP counting and
the "alternative in RAM" workload run only when the files fit in less than about half of the RAM;
otherwise they are skipped and `environment.csv` records `http_measured=no` and `ram_measured=no`.
Two shards of ImageNet-1k fit, but the whole dataset does not.
