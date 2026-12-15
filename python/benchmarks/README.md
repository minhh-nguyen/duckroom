# Benchmarks

Compare the layouts of a parquet image dataset on this machine: the original files, the small index file `duckroom.index()` writes, and an ML baseline. Times are local reads with the files in the OS page cache. Bytes and requests are
counted by an HTTP server on this machine: they show what DuckDB asks for, not how fast a network is.

## Run

From the python folder, with the extension built (`make` in the repository root):

```sh
benchmarks/run_all.sh
```

It runs three datasets **one after the other, never in parallel** (each run uses every core, and two
at once disturb each other's times): timm_oxford-iiit-pet, uoft-cs_cifar10 and two shards of
ILSVRC_imagenet-1k. Each workload runs 5 times. It writes `benchmarks/results/<name>/` with `comparison.csv` (median, min, max),
`raw.csv` (every run), `environment.csv` (machine, versions, extension, thresholds, layouts,
skipped workloads) and `report.png`. One dataset only:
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

- `--layouts`: comma list from `original`, `index`. The default is both.
  `original` is required.
- `--skip`: comma list of workload names to leave out, for example
  `--skip random_epoch_read_decode_resize`.
- `--reps`: repeats of each workload (default 10).
- `--image`, `--label`: column names, e.g. `img.bytes` and `label` for CIFAR-10 (defaults
  `image.bytes` and `labels`).

`plot_benchmark.py <results-folder>` draws `report.png` from whatever layouts are in
`comparison.csv`.

## Layouts

| Layout     | What it reads                                                                                                               |
| ---------- | --------------------------------------------------------------------------------------------------------------------------- |
| `original` | The original parquet files                                                                                                  |
| `index`    | The index file from `duckroom.index()`; images come straight from the original files, without the rest of their page        |
| `ml`       | ML baseline: PyArrow + Pillow in one Python process; image bytes and labels are loaded once into RAM, then read from memory |

For the `index` layout, HTTP fetch workloads are skipped because the index reads local files only,
and `sequential_read_all_images` reads the original files. `run_index` times how long `index()`
takes to write the index file.

The `ml` baseline runs only when the source files fit in half the RAM. It records `run_ml_load`
(reading the parquet files with PyArrow and materializing image bytes in Python lists) and the same
workloads as the other layouts, using Pillow and Python loops instead of DuckDB. Its rows use
`threads=1` because it is one Python process. HTTP workloads are not measured for `ml`, and its
lookup workloads (`fetch_1_image`, `fetch_100_ids`) are list indexing, not reads from storage.

## What is measured

The SQL baseline is the same SQL on the original parquet files, which is what a user does with
DuckDB without `index()`. The `ml` baseline uses PyArrow + Pillow instead. Thresholds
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

## Training benchmarks

`local_benchmark.py` compares layouts. The in-RAM training benchmark checks the cost of using
duckroom in a training loop: prepare the data, keep images with `size` >= median, drop exact
duplicates, then read decoded batches through a PyTorch `DataLoader`. There is no model.

| Script            | Files at the start of an epoch | Readers                         |
| ----------------- | ------------------------------ | ------------------------------- |
| `train_in_ram.py` | in the page cache              | `ram`, `hf`, `duckroom`, `seek` |

- `ram`: every image in a Python list. `hf`: `load_dataset()`, which writes an Arrow copy.
- `duckroom`: the package as it is. `seek`: a prototype that reads from the middle of a page
  (`page_seek.py`). The package now reads the same way, so use `duckroom` for published numbers.

Run it from the python folder:

```sh
export DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension
export PYTHONPATH=.
uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow --with numpy \
  --with torch --with datasets --with psutil python \
  benchmarks/train_in_ram.py "data/timm_oxford-iiit-pet/train-*.parquet" \
  --out benchmarks/results/pet-train-in-ram
```

Then draw a `report.png`:

```sh
uv run --no-project --with matplotlib python benchmarks/plot_training.py \
  benchmarks/results/pet-train-in-ram
```

Options: `--readers`, `--workers` (default `0,4,8`), `--reps` (default 3), `--image` and `--label`.

`summary.csv` has the median images/s with min and max, the preparation and cleaning time, the time
to the first batch, the new disk space, and the memory of the process and its workers.
`images_per_s` leaves out the first batch. `memory_mb` leaves out memory shared between processes,
such as the page cache.

### Results

Median images/s of 3 epochs on Oxford-IIIT Pet, in RAM. "Before" is `pet-train-in-ram`, with
`fetch()` reading through DuckDB. "Now" is `pet-train-in-ram-new`, with `fetch()` reading each image
from its place in the original file.

| Workers | duckroom before | duckroom now | `load_dataset()` now | All images in RAM now |
| ------- | --------------- | ------------ | -------------------- | --------------------- |
| 0       | 440             | 565          | 573                  | 571                   |
| 4       | 1331            | 1912         | 1982                 | 1966                  |
| 8       | 1628            | 2991         | 2916                 | 2846                  |

With 8 workers the epochs vary a lot (`load_dataset()`: 2241 to 3044), so do not rank the readers
there.
