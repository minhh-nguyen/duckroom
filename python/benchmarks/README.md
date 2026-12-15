# Benchmarks

Compare a parquet image dataset with the files `optimize()` writes from it, on this machine.

## Run

From the python folder, with the extension built (`make` in the repository root):

```sh
benchmarks/run_all.sh
```

It runs five datasets **one after the other, never in parallel** (each run uses every core, and two
at once disturb each other's times): beans, Falah_Alzheimer_MRI, timm_oxford-iiit-pet,
microsoft_cats_vs_dogs (both shards as one dataset) and uoft-cs_cifar10. Each runs 10 times. It
writes `benchmarks/results/<name>/` with `comparison.csv` (median, min, max), `raw.csv` (every
run), `environment.csv` (machine, versions, extension, thresholds) and `report.png`. Allow about
two hours. One dataset only: `benchmarks/run_all.sh cifar10-local`.

The datasets must already be in `data/` (not committed). The script stops if the extension is
missing. `DUCKROOM_EXTENSION` picks the build; `environment.csv` records which one was used.

## What is measured

The baseline is the same SQL on the original parquet files, which is what a user does without
`optimize()`. Thresholds come from the data, so every dataset gets the same kind of workload:
"size >= median" keeps half of the images, whatever the dataset. The layouts must return identical
answers, or the run stops.

| Workflow | Workload |
| --- | --- |
| Clean the data | count images with `size` >= median; also `width` >= median when widths differ |
| Filter, then train | filter by size, then read the kept images in random order |
| Few-shot subset | 32 random images of the most common class |
| Error analysis | fetch 100 given ids |
| Find duplicates | images whose md5 appears more than once |
| Dataset statistics | images per format and size |
| Training | random epoch (read only, and with decode + resize), read all in order, fetch 1 image |
| Labels | count per label |
| Alternative | read the dataset into memory once |

Bytes and requests are counted by an HTTP server on this machine: they show how much DuckDB asks
for, not how fast a network is.
