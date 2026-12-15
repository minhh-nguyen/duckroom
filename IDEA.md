# The idea behind this extension

## v0.1.1

**Audit and select image training data with SQL, before you decode a single pixel.**

duckroom reads an image folder, a parquet file or a Hub URL, and returns metadata as SQL columns:
format, width, height, size, EXIF, GPS, C2PA and the declared AI label. A training script uses
those columns to decide which images go to the model. A thin loader then reads the chosen rows.

**New direction, 2026-12-15: `index()` first.** It reads images from the original parquet files through a
small index, instead of writing every image again. The plan is in `docs/index-plan.md`, and it replaces
the order below.

**Direction, 2026-12-14: parquet first.** Step 1 is `optimize()`: it rewrites an image parquet file
so that SQL can filter it and fetch single images without reading everything. Step 2 is
`manifest()`, step 3 is `dataset()`.

**Result, 2026-12-15:** `optimize()` is written and measured. It is a clear gain for metadata filters,
a small one for training from a local disk, and a simulated network made random reads **slower**. See
"Benchmark of `optimize()`" below.

`audit()` is **not** in that order. It comes after the loader, as step 4, and until it exists the
SQL queries in this file do the same job. The pipeline table and the example below use this order.

Training stays in PyTorch. We do **not** build training inside SQL, an image decoder in C++, or a
competitor to LanceDB or Deep Lake.

## What is new, and what is not

A first check of the tools that exist. "Not found" does not mean "does not exist".

| Part                                                                | New?             | What exists                                                                                                               |
| ------------------------------------------------------------------- | ---------------- | ------------------------------------------------------------------------------------------------------------------------- |
| SQL → PyTorch batches                                               | no               | DuckDB's official PyTorch guide: filter in SQL, stream batches with `to_arrow_reader`. No images, no shuffle, no workers. |
| A loader with filter, shuffle, several workers                      | no               | LanceDB `StreamingDataset` has all of it, but the data must be inside a LanceDB table.                                    |
| Read `hf://`, filter, no import                                     | no               | `datasets` streaming has `columns` and `filters`; Daft reads `hf://` and decodes images.                                  |
| Find broken and duplicate images                                    | no               | fastdup, CleanVision.                                                                                                     |
| EXIF, C2PA and AI label as SQL columns, for a folder and for a BLOB | **probably new** | I found no other DuckDB extension or loader that does this.                                                               |

So the honest claim is: DuckDB has a PyTorch guide for numeric data, and no loader built for
images. The metadata columns are the part that is different.

## The pipeline

Already built: the extension in C++ (`read_exif` and `image_metadata`). The table lists the
Python steps, in the order to work on them.

| Step                     | What it does                                                                                                                                                                                                                                                 | Status                  |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----------------------- |
| 1. `duckroom.optimize()` | Rewrites an image parquet: metadata as columns, one image per page, page index                                                                                                                                                                               | exists                  |
| 2. `duckroom.manifest()` | Writes the chosen rows to a small parquet: `file`, `file_row_number`, `md5`, width, height, size, label, split, source, bucket; for an optimized file, `id`, label, split. Reproducible. Later runs reuse the metadata without reading the image bytes again | to build                |
| 3. `duckroom.dataset()`  | Thin loader that reads the rows the manifest names, for PyTorch. Local files only in v0.1                                                                                                                                                                    | to build                |
| 4. `duckroom.audit()`    | Report: format, size and width spread, class balance, exact duplicates, train/test leakage, declared AI images, and the two kinds of `NULL` header                                                                                                           | later, after the loader |
| 5. `duckroom.export()`   | Decodes once to raw pixels for faster epochs                                                                                                                                                                                                                 | later, if slow          |

## What duckroom does not store

The extension registers two functions: `read_exif` and `image_metadata`. It writes no table, keeps
no cache, and has no state between queries. A query reads files and returns rows; nothing stays
behind. To keep a result, write it yourself:

```sql
CREATE TABLE photos AS SELECT * FROM read_exif('~/Pictures/**/*');
COPY (SELECT * FROM read_exif('beans/data/*')) TO 'photos.parquet';
```

What follows from this:

- **A changed file shows up in the next query.** There is nothing to refresh, and no stale copy to
  invalidate.
- **There is no hidden copy on disk.** The dataset can be larger than free space, and nothing is
  written without the user asking.
- **The original file has no index for one row**, so the loader must read in batches. See the
  loader notes. An optimized file does have a page index, and that is the gain of `optimize()`.
- **Remote files work through DuckDB's file system**, not through duckroom, so `httpfs` must be
  loaded. Verified: with `LOAD httpfs`, `read_exif('http://127.0.0.1:8765/a.jpg')` returned
  `jpeg`, `16×12`, `iPhone 15`. duckroom has no network code of its own.
- **The cost is a read on every query.** The page cache hides this for local files. For `hf://`
  the bytes cross the network each time, so write the metadata out once, in a manifest or an
  optimized parquet.

**The Python package is not the extension.** `manifest()` and `optimize()` do write files, but only
under the path the caller gives, and only when the caller asks. Nothing is written behind the user's
back. A cache that `dataset()` fills by itself would break that rule, so v0.1 has none.

Keep this property. A cache of our own would add questions about stale data, disk size and
threading, and this project is small on purpose. Say it in the README, because a user cannot see it
from the outside.

## The normal flow (no duckroom)

### A1. The `datasets` library

```python
from datasets import load_dataset

ds = load_dataset("AI-Lab-Makerere/beans", split="train")
image, label = ds[0]["image"], ds[0]["labels"]   # decodes one image with PIL
print(ds.features["labels"].names)               # class names, taken from the README
```

Good: 3 lines and it runs. It gives the class names. It downloads once.
Limits: the images live in an Arrow cache, so you cannot query them with SQL. To check the dataset
you write Python loops, and each row you touch is decoded, unless you ask for `Image(decode=False)`.

### A2. Parquet by hand

What you write when the data is already a parquet file:

```python
import io, duckdb, numpy as np, torch
from PIL import Image

con = duckdb.connect()
rows = con.sql("SELECT image.bytes, labels FROM 'beans/data/train-*.parquet'").fetchall()
# the same filter as the duckroom example below; open() reads the header only
rows = [(blob, label) for blob, label in rows if Image.open(io.BytesIO(blob)).width >= 200]

class Beans(torch.utils.data.Dataset):
    def __init__(self, rows, size=224):
        self.rows, self.size = rows, size

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        blob, label = self.rows[i]
        img = Image.open(io.BytesIO(blob)).convert("RGB").resize((self.size, self.size))
        x = torch.from_numpy(np.asarray(img, dtype="uint8")).permute(2, 0, 1).float() / 255
        return x, label
```

Good: no `datasets` dependency, you control the decoding.
Limits:

- `fetchall()` holds all 137 MB of JPEG in memory before the first image is decoded.
- **A size filter is not impossible without duckroom.** `Image.open()` reads the header only, so
  `.size` is available before any pixel is decoded. The gain of duckroom is one SQL query instead
  of a Python loop. It is also 1.9× faster on beans with one thread, but that is only 13 ms (see
  the measurements below).
- **Filtering metadata does not save I/O.** `image_metadata(image.bytes)` still reads the whole
  image column. You save decode CPU, not bandwidth. `optimize()` fixes this: pay once, reuse.
- **Random access needs care.** Parquet is read by row group, not by row, so `dataset[i]` is not a
  pointer jump. It is not a blocker either: fetching 32 random images in one query takes 0.30 s
  for the whole split (table below). The loader must work in batches, not rows.
- Nothing tells you which row is a broken file, a duplicate, or an image that is in both train and
  test, until training fails or the accuracy looks too good.
- Camera, GPS, C2PA and AI labels are not read at all.
- The code is hard-wired to the column names of one dataset. `labels` becomes `label`, `image.bytes`
  becomes `img`, and it breaks.

## The target flow (with duckroom)

```python
# train_beans.py
import torch, duckroom

# Download the dataset once (hf download ...). v0.1 reads local files only, so every call below
# takes a local path or a manifest, never a Hub name.
DATA = "beans/data"
CLASSES = ["angular_leaf_spot", "bean_rust", "healthy"]

# 1. Rewrite each split once: metadata as columns, one image per page, page index.
# The original file is never changed. This step is what makes the loader fast.
train_o = duckroom.optimize(DATA, split="train", classes=CLASSES, out="beans-opt/train")
val_o = duckroom.optimize(DATA, split="validation", classes=CLASSES, out="beans-opt/validation")
test_o = duckroom.optimize(DATA, split="test", classes=CLASSES, out="beans-opt/test")

# 2. Choose the rows once, save one manifest per split.
# split is required: without it one call can take train and test together.
# width >= 200 drops rows whose header duckroom cannot read, so check width_null first.
# On an optimized file the manifest is small: id, label, split. md5, width and size are
# columns of the optimized file, so the manifest does not copy them.
train_m = duckroom.manifest(train_o, where="width >= 200", out="beans-train.parquet")
val_m = duckroom.manifest(val_o, out="beans-validation.parquet")
test_m = duckroom.manifest(test_o, out="beans-test.parquet")

# 3. Thin loader over the manifest
train = duckroom.dataset(train_m, size=224)
val = duckroom.dataset(val_m, size=224)
test = duckroom.dataset(test_m, size=224)   # final score only
print(train.classes)          # ['angular_leaf_spot', 'bean_rust', 'healthy'] — from the manifest
print(len(train), train[0][0].shape)   # 1034  torch.Size([3, 224, 224])

# 4. Audit the optimized files: one query over the metadata, no decode.
#    audit() is built last, so today use the SELECT statements further down.
report = duckroom.audit("beans-opt")
print(report)
# rows=1034  classes={'angular_leaf_spot': 345, 'bean_rust': 348, 'healthy': 341}
# format={'jpeg': 1034}  size=85..209 KB  width=500..500
# format_null=0  width_null=0  duplicate_bytes=0  declared_ai_created=0  declared_ai_edited=0
# leakage={'train/validation': 0, 'train/test': 0, 'validation/test': 0}

# 5. Train: this part is plain PyTorch
model = torch.hub.load("pytorch/vision", "resnet18", weights=None, num_classes=3)
dl = torch.utils.data.DataLoader(train, batch_size=32, shuffle=True, num_workers=4)
opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
for epoch in range(5):
    for images, labels in dl:          # images: float32 [32,3,224,224]
        loss = torch.nn.functional.cross_entropy(model(images), labels)
        opt.zero_grad(); loss.backward(); opt.step()
```

### The SQL behind the manifest, and the audit queries

These queries run today:

```sql
-- class balance, and how many rows have a header duckroom can read
SELECT labels, count(*) AS n,
       count(image_metadata(image.bytes).width)  AS has_width,
       count(image_metadata(image.bytes).device) AS has_device
FROM 'hf://datasets/AI-Lab-Makerere/beans/data/train-*.parquet'
GROUP BY labels;

-- exact duplicates inside a split
SELECT md5(image.bytes) AS h, count(*) AS n
FROM 'beans/data/train-*.parquet' GROUP BY h HAVING count(*) > 1;

-- images that sit in two splits. Run it for all three pairs:
-- train/validation, train/test, validation/test
SELECT count(*) FROM (
  SELECT md5(image.bytes) AS h FROM 'beans/data/train-*.parquet'
  INTERSECT
  SELECT md5(image.bytes) AS h FROM 'beans/data/test-*.parquet'
);

-- where the loader finds a row again: file, plus its number in that file
SELECT filename, file_row_number, labels
FROM read_parquet('beans/data/train-*.parquet', file_row_number = true) LIMIT 3;
```

`md5(image.bytes)` works on a BLOB, so an exact duplicate or a split leak is one query.
`duplicate_paths` is not a duplicate check: the same photo can have two paths and different paths
can hold the same photo. Use the hash.

`file_row_number = true` is a DuckDB parquet option, and it works on beans. Those two columns are
what a manifest needs to point back at a row.

Note: `md5()` is built into DuckDB. The leak check is useful, but it is not a duckroom feature;
anyone can write that query. It also finds only byte-identical copies, not a resized or re-encoded
one.

## What `audit()` must report

- format, and the count of rows where `width IS NULL`. Two different problems give `NULL` in
  `width`, and a filter like `width >= 200` drops both without a word. Measured on purpose:

  | File                                     | `format` | `width` |
  | ---------------------------------------- | -------- | ------- |
  | a JPEG cut off at 120 bytes              | `jpeg`   | `NULL`  |
  | a RIFF/WebP header with nothing after it | `NULL`   | `NULL`  |

  So report two counts: `format_null` (not an image, or not a supported format) and `width_null`
  (the format is supported but the header is broken). Keep the junk rows and training breaks
  later; drop every unsupported row and you lose good images. The real fix for WebP is to read the
  RIFF header in the extension: 30 bytes, no decoder needed.

- size, width and height spread: min, max, and a few buckets. This is also what aspect-ratio
  bucketing needs later.
- class balance per split.
- exact duplicate bytes, inside a split and across splits (leakage).
- images that declare themselves as AI, counted in two groups: made by AI
  (`source_type LIKE '%trainedAlgorithmicMedia'`) and only edited by AI
  (`source_type LIKE '%compositeWithTrainedAlgorithmicMedia%'`). A user who wants to drop AI images
  needs to know which group is in the data, so do not merge the counts.
  `width_null` is **not** a full check. A JPEG cut off in the middle of the pixels still has a valid
  header, so it counts as a good row. Do not add a second column called `broken_headers`: it would
  count the same rows.

## What `optimize()` must do

Parquet is built to scan many rows of small columns. Training needs a few random rows of one huge
column. `optimize()` stores the metadata as columns and gives every image its own page, so DuckDB can
skip the images a query does not need. The measured effect is in the benchmark section below.

Input: a parquet dataset. Output: new parquet files; the original is never changed.

- **Metadata columns**: `id`, `width`, `height`, `format`, `size`, `md5`, `device`, `source_type`,
  next to the original columns. A name that already exists must give an error, not be overwritten.
- **`id` is a row number, sorted, unique over all files.** Fetch with `WHERE id IN (...)`. A filter
  on `file_row_number` does not use the page index in DuckDB 2.0.1 and still reads 14 MB.
- **Image column**: no compression, no dictionary, one image per page, page index on.
- **Row groups of about 100 rows**, as the Hub uses for images.
- **Keep the `huggingface` metadata**, which holds the class names. It also lists the columns, so
  check that `load_dataset` still opens a file with the new ones.

DuckDB wrote no page index in our tests, so writing needs pyarrow, a new dependency:

```python
pq.write_table(table, out, compression="none", use_dictionary=False, row_group_size=100,
               write_page_index=True, data_page_size=1, write_batch_size=1)
```

Write one row group at a time (`ParquetWriter`), so a dataset larger than memory works.

Covered by the tests: every image has the same bytes before and after; `id` is sorted and unique over
several files; the page index exists and the image column is uncompressed; `NULL` and broken images
are kept; class names survive; a filter by `id` returns the right image and label.

Not in scope: a loader that reads by byte offset. After a file is rewritten, old offsets return
wrong bytes without an error, and the page index already gives most of the gain. `md5` shows that
bytes changed later; it does not show that an image was broken from the start.

**When to stop:** if on real S3 the new file is not clearly faster than the original, keep the
metadata columns and drop the random-access part. The simulation below already points that way.

## Benchmark of `optimize()`, 2026-12-15

Beans train, 1034 images, Apple M5, 10 threads, DuckDB 2.0.1, file in the OS page cache, median of 10
runs. Script: `python/benchmarks/local_benchmark.py`. Results and a chart:
`python/benchmarks/results/beans-local/`.

### On the local disk

| Work                                      | Original | Optimized | Gain      |
| ----------------------------------------- | -------- | --------- | --------- |
| Filter on `width`                         | 9.9 ms   | 0.5 ms    | 19.9×     |
| Random epoch, read only                   | 292 ms   | 45 ms     | 6.5×      |
| Fetch 1 image                             | 1.9 ms   | 0.54 ms   | 3.5×      |
| Read every image in order                 | 17.5 ms  | 15.0 ms   | 1.16×     |
| **Random epoch, read + decode + resize**  | 2154 ms  | 1925 ms   | **1.12×** |
| Count by label                            | 0.79 ms  | 1.00 ms   | 0.78×     |
| Read the original into RAM once, then use | 17 ms    | -         | -         |

- **The page index brings most of the read gain.** The same file without it needs 230 ms per epoch:
  no compression saves 62 ms, the index saves 185 ms.
- **The cost is small.** The rewrite takes 0.29 s and the file grows by 0.9%. On read time alone the
  rewrite pays for itself in the second epoch.
- **Training gets 12% faster, not 6.5×,** because decode takes about 1.9 s of the epoch.
- **If the dataset fits in RAM, `optimize()` is not the answer for reading.** Loading the original
  once takes 17 ms, and every later epoch reads for free.

### Over HTTP, no network delay

Bytes and requests that DuckDB asks from a server on the same machine:

| Work                             | Original          | Optimized        |
| -------------------------------- | ----------------- | ---------------- |
| Filter on `width`                | 144 MB, 74 GET    | 0.26 MB, 1 GET   |
| Fetch 1 image                    | 13.8 MB, 8 GET    | 0.41 MB, 6 GET   |
| Batch of 32 random images        | 130 MB, 67 GET    | 7.5 MB, 62 GET   |
| Random epoch, 33 batches         | 4448 MB, 2283 GET | 167 MB, 2302 GET |
| The original file once, in order | 144 MB, 74 GET    | -                |

Even here, one random epoch over the optimized file moves more bytes than the whole original file.

### Over HTTP, simulated delay

A separate check, not part of the script: the same server waits 30 ms before every answer and shares
one bandwidth limit. Batches and single images are the median of 5; the last two rows are one run.

| Work                                 | 30 ms, 10 Gbit/s | 30 ms, 1 Gbit/s |
| ------------------------------------ | ---------------- | --------------- |
| 1 image, original                    | 121 ms           | 212 ms          |
| 1 image, optimized                   | 216 ms           | 214 ms          |
| Batch of 32, original                | 234 ms           | 1123 ms         |
| Batch of 32, optimized               | 304 ms           | 723 ms          |
| **Random epoch, optimized**          | **9.8 s**        | **23.6 s**      |
| **The original file once, in order** | **0.25 s**       | **1.3 s**       |

- **With delay, the optimized file is slower for one image and for a batch, unless bandwidth is the
  limit.** It saves bytes, not round trips.
- **DuckDB reads more when the server is slow:** a batch of 32 grows from about 7 MB to 45-75 MB, and
  an epoch to about 2 GB. The cause is not known yet; a prefetch that adapts to the delay is a guess.
  So the 7.5 MB above is **not** what a real network will see.
- **Downloading the file once beats remote random reads** by 18 to 39 times here, in the first epoch.

This is a simulation, not S3. It is enough to change the order of the work, not enough to publish.

### Is the benchmark correct?

Yes, for what it claims. It checks that all layouts return the same rows, uses a new connection for
every measurement, shuffles the order, keeps every repeat, and has a layout without the page index. A
second run gave the same times within about 5% for every epoch and image read; queries under 1 ms
moved more. The server sends as many bytes as it counts. Limits:

- **No network time.** The HTTP part counts bytes with no delay, and the delay changes the bytes.
- **One small, clean dataset** that fits in RAM: every image is 500×500, the page cache is warm.
- **`0.26 MB` for the width filter is one 256 KiB read,** not the size of the column, which is about
  27 KB here. Do not scale it to a larger file.
- **The batch counts vary between runs** (7.5 and 6.8 MB), because the order of the threads does.
- **The column `labels` is fixed in the script,** so another dataset needs a change.

### Verdict

1. **Keep `optimize()` for the metadata columns.** Filtering without reading images is the strong,
   certain gain, on disk and over a network.
2. **Do not sell it as faster training.** The honest number is 12% on a local disk.
3. **Do not train with random reads over a network.** Download once, then read locally. This is also
   the simple answer to "cloud storage, then a local cache" at the end of this file.
4. **The random-access gain is for local data larger than RAM.** This is the case it should win, and
   it is not measured yet.

## The manifest

One small parquet per split. `manifest()` writes it, the loader reads it.

Most of the columns depend on which file it points at, so do not keep one fixed list:

- **For the original parquet:** `file`, `file_row_number`, `md5`, `width`, `height`, `size`, `label`,
  `split`, `source`, `bucket`.
- **For a file made by `optimize()`:** `id`, `label`, `split` only. The metadata columns are already
  in that file, so copying them into the manifest would give the same numbers in two places, and
  they drift apart.

**The manifest holds no pixels.** It says which rows to read; the loader still reads the image
file. Without `file` and `file_row_number`, or `id` for an optimized file, the rows cannot be found
again, so that pointer column is not optional.

It also carries the class names, in the parquet `KV_METADATA`: without them, `label` is only 0, 1, 2
and `train.classes` has nothing to read. The workaround works: `COPY ... (FORMAT parquet,
KV_METADATA {classes: '["a", "b"]'})` writes it, and `parquet_kv_metadata('file.parquet')` reads it
back. The value comes back as a BLOB, so cast it to `VARCHAR` and parse the JSON list.

Reasons for it: the image bytes are read once for the audit, not on every run; the exact training
set is reproducible; and two manifests can be compared with SQL (`EXCEPT` on `md5`) or by exporting
to CSV. Parquet is binary, so `diff` does not work on it.

## Measurements on beans, 2026-12-14

beans is 1034 train, 133 validation, 128 test images, all 500×500 JPEG.

| Fact                                 | Value                                      |
| ------------------------------------ | ------------------------------------------ |
| rows / classes                       | 1034; 345 / 348 / 341                      |
| format                               | 1034 jpeg                                  |
| width, height                        | 500, 500 for every row                     |
| file size                            | 86,708 to 213,864 bytes (84.7 to 208.9 KB) |
| camera or software tag               | 0 of 1034                                  |
| duplicate byte groups in train       | 0                                          |
| image bytes shared by train and test | 0                                          |
| JPEG bytes vs parquet file           | 137.1 MB vs 137.0 MB, zstd also 137.0 MB   |

Times, warm page cache, one machine, extension loaded from a local build:

| Query                                                                    | Time        |
| ------------------------------------------------------------------------ | ----------- |
| `count(*)` on the train parquet, no blob column                          | 0.02–0.03 s |
| `count(*) WHERE image_metadata(image.bytes).width >= 200` (reads 137 MB) | 0.03–0.04 s |
| `md5` of every byte, train vs test, plus duplicates inside train         | 0.21 s      |

Read these numbers with care: 1034 rows on a fast laptop, data already in cache. They show the
audit costs about nothing at this size. They say nothing about 1 TB over the network, where the
bytes, not the CPU, set the time.

Compared with a PIL loop, on another machine. Both run in one Python process, apply the same filter
(`width >= 200`) and return the same 1034 row numbers. Median of 20 runs, warm page cache:

| Method                                        | DuckDB, 1 thread | DuckDB, 10 threads |
| --------------------------------------------- | ---------------- | ------------------ |
| duckroom, SQL filter                          | 14 ms            | 11 ms              |
| PIL loop: fetch bytes, `open()`, test `.size` | 28 ms            | 26 ms              |
| only fetch the bytes into Python, no PIL      | 20 ms            | 18 ms              |
| duckroom is faster by                         | 1.9×             | 2.4×               |

The thread count applies to DuckDB only; the PIL loop itself always runs on one thread, so 1.9× is
the fairer number. Most of the PIL time is copying the image bytes into Python, not parsing
headers. beans images are all 500 px wide, so the filter drops no row here.

Decoding all 1034 images with PIL takes 0.9 s on one thread. duckroom does not decode.

**Speed is not the reason to use duckroom.** The value is one query that returns size, EXIF, C2PA,
hash and leakage together.

Random access on the local file, same machine:

| How the loader reads 1034 images       | Time                                    |
| -------------------------------------- | --------------------------------------- |
| sequential, one scan                   | 0.03 s                                  |
| random, 32 images per query            | 0.30 s                                  |
| random, 1 image per query              | about 1.9 s (estimated from 200 images) |
| PIL decode, one thread, for comparison | 0.9 s                                   |

So the loader must fetch a whole batch in one query, not one row at a time. PyTorch supports this
through `__getitems__`, so `shuffle=True` still works and the loader does not write its own
shuffle. These times are with the file in the page cache. Over `hf://`, download the file first;
v0.1 reads local files only.

### Why reading on demand is cheap

Four things in the code keep a query small:

- **Only the columns a query asks for.** `count(*)` and `SELECT filename` open no file. `size` opens
  the file and reads no bytes. Only a query that needs metadata reads the file.
- **A bounded read.** The first read is 64 KB. If a metadata block runs past it (a large C2PA
  manifest), the read doubles: 128 KB, 256 KB, and so on, up to 4 MB. A 50 MB photo is never read
  whole.
- **One thread per file**, capped by DuckDB's `threads` setting. Files do not wait for each other.
- **Batches of 2048 rows**, so memory does not grow with the dataset.

Measured here: 1000 copies of one 178 KB JPEG (172 MB in total), all in page cache.

| Query                                          | 1 thread, first run | 1 thread, later runs | 8 threads |
| ---------------------------------------------- | ------------------- | -------------------- | --------- |
| `count(device), count(width)` (reads metadata) | 0.13 s              | 0.03 s               | 0.02 s    |
| `count(*)`                                     | 0.02 s              | 0.02 s               | 0.02 s    |
| `count(filename)`                              | 0.02 s              | 0.02 s               | 0.02 s    |
| `sum(size)`                                    | 0.02 s              | 0.02 s               | 0.02 s    |

**I could not measure the gain from threads.** Starting the process costs about 0.02 s, which is
the whole difference at this size. Show a scaling number only with larger files or a slower disk.

## Loader notes

A draft loader already runs with PyTorch: it reads the manifest, asks for 32 images in one query
through `__getitems__`, and decodes with PIL. Two epochs, 1034 images in each, `shuffle=True`.

| Workers | Time per epoch                                            |
| ------- | --------------------------------------------------------- |
| 0       | 2.2 s                                                     |
| 4       | 0.7 s (first epoch 1.6 s: the workers start with `spawn`) |

Measured on another machine, file in the cache. `DataLoader` does the shuffle and the split across
workers, so the loader does not have to.

Four rules that come from writing it:

- **One DuckDB connection per worker.** A `Connection` cannot be pickled. On macOS every worker
  starts with `spawn`, so a connection opened before the `DataLoader` breaks the run. Open it when
  needed and drop it in `__getstate__`.
- **Join on the row pointer, not on row order.** `WHERE file_row_number IN (...)` does not promise
  the order of the rows. Pair each blob with its label by `file_row_number`, or by `id` in a file
  made by `optimize()`, or the labels can shift without any error.
- **Two kinds of `NULL`.** `format IS NULL` means the bytes are not a supported image. `format` is
  set but `width IS NULL` means the header is broken. `audit()` must count them apart.
- **`split` is required in `manifest()`.** Without it one call can take all splits: 1295 rows
  instead of 1034, and the model trains on its own test images. That is the exact leakage this
  tool exists to stop.

## The comparison

|                                   | Normal flow (A2)            | Target flow (B)                     |
| --------------------------------- | --------------------------- | ----------------------------------- |
| Start                             | `pip install datasets`      | `LOAD duckroom`                     |
| Read a folder of images           | write a `glob` loop         | `read_exif('data/**/*')`            |
| Read Hub parquet                  | `load_dataset`              | `read_parquet('hf://datasets/...')` |
| Class names                       | read the README by hand     | stored in the manifest              |
| Column names differ per dataset   | breaks                      | normalized                          |
| Drop small images                 | header read in a loop       | one SQL filter                      |
| Camera, GPS, C2PA, AI label       | not available               | columns in the same query           |
| Duplicates and train/test leakage | by hand                     | `md5(image.bytes)`                  |
| Memory before the first batch     | all rows, with `fetchall()` | one batch from the manifest         |
| Same rows on every run            | write it yourself           | the manifest                        |
| Several GPUs                      | split by hand               | split by row number                 |
| Lines of code to the first batch  | about 25 (estimate)         | about 5 (estimate)                  |

Where the normal flow is better: fewer dependencies (duckroom adds DuckDB and a C++ extension), and
`datasets` already covers most of this for Arrow data.

## Where this can fail

- **The demo dataset is wrong.** beans has one size, no EXIF, no duplicates and no leakage. It
  cannot show the value of an audit. Pick a messy dataset for the audit: several sizes,
  unsupported formats, duplicate images, and photos with real EXIF.
- **SQL only filters on what duckroom can see.** Blurry images, wrong labels and cut-off pixels
  need the pixels. Do not promise that.
- **The loader is thin on purpose.** Batches in one query, `__getitems__`, prefetch and
  multi-worker sharding. If those take over the project, use Lance instead of building them.
- **Leakage checking is not a differentiator.** Plain SQL does it. Only byte-identical copies are
  found. The metadata and C2PA columns remain the part that is different.

## Next work

1. Measure `optimize()` on a local dataset larger than RAM, with a cold cache. Compare the original
   file and Lance, with decode in several workers.
2. Find out why DuckDB reads more when the server is slow, and whether a setting stops it. Measure on
   real S3, same region, only if it does; otherwise the rule is: download first.
3. Write `manifest()`, then `dataset()`. Then the demo: small CNN, accuracy, epoch time.
4. Run `audit()` on a messy dataset. Candidate: `microsoft/cats_vs_dogs` (722 MB). Its first 300
   images have 200 different sizes, and 41 have a camera tag, from 36 models. It has only a train
   split, so it cannot show leakage between splits.
5. Time `audit()` there against a Python loop that opens every image with PIL and reads `.size`.
   Publish both numbers.
6. Read the WebP header in the extension, **if** the dataset has WebP files. Otherwise leave C++
   alone.
7. Faster epochs on a local disk are a decode problem: decode and resize take 1.75 s for 1034
   images, reading takes 0.31 s. If `export()` is built, store resized pixels in `.npy`, not in
   parquet: 0.012 s against 0.46 s per epoch.

## Open questions

- Decoder: PIL (simple), `torchcodec` (faster, returns tensors), or a C++ decoder in the extension.
  Start with PIL.
- Leakage by hash finds exact copies. Near-duplicates (resized, re-encoded) need a perceptual hash
  and a decoder. Out of scope for v0.1.
- Detection datasets store boxes as a list per row. The loader must pass the row through without
  forcing one image. Not in v0.1.
- What does "embedded" mean in the cache note: encoded image bytes, or a model embedding? See the
  section at the end. The answer changes the pipeline.
- A `bucket` column is not enough for aspect-ratio bucketing: it also needs a batch sampler that
  reads only one bucket per batch. After v0.1.

## Idea to keep: cloud storage, then a local cache

An idea, not a decision. The shape is:

1. The images live in cloud storage (`hf://`, S3).
2. Read them once and write a **persistent cache on the local disk**. The cache holds the encoded
   image bytes and the metadata columns, not decoded pixels.
3. Training and validation read only the cache. The network is touched once.
4. The bottleneck is time: the first run pays for the download, and every run pays for decode.

This is close to `optimize()`, which also writes an encoded file with the metadata columns. Build
one of them, not both, and pick after measuring on S3. To record: how long the first run takes
against the second, and whether the cache file must stay local.

### "Embedded" is not decided

Your note said "embedded, not raw image". That has two readings, and they are different projects:

- **Encoded bytes.** The cache holds the JPEG or PNG as it is, and the loader decodes as today.
  `optimize()` covers this case, so the cache adds little.
- **An embedding.** The cache holds a vector from a model, for one image each. That is not a
  training input for a classifier: it is useful for search, clustering and near-duplicate checks,
  and it needs a model to build it. `optimize()` cannot replace it.

Say which one you mean before writing code. If it is the second, it belongs to a different step in
the pipeline, not to `optimize()`.
