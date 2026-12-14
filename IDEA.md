# The idea behind this extension

## v0.1.1

**Audit and select image training data with SQL, before you decode a single pixel.**

duckroom reads an image folder, a parquet file or a Hub URL, and returns metadata as SQL columns:
format, width, height, size, EXIF, GPS, C2PA and the declared AI label. A training script uses
those columns to decide which images go to the model. A thin loader then reads the chosen rows.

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

| Step                          | What it does                                                                                                                                                                                                      | Status                       |
| ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------- |
| 1. `duckroom` extension (C++) | Metadata columns over a folder, parquet or `hf://`                                                                                                                                                                | exists                       |
| 2. `duckroom.audit()`         | Report: format, size and width spread, class balance, exact duplicates, train/test leakage, declared AI images, rows with unreadable headers                                                                      | to build                     |
| 3. `duckroom.manifest()`      | Writes the chosen rows to a small parquet: `file`, `file_row_number`, `md5`, width, height, size, label, split, source, bucket. Reproducible. Later runs reuse the metadata without reading the image bytes again | to build                     |
| 4. `duckroom.dataset()`       | Thin loader that reads the rows the manifest names, for PyTorch. Local files only in v0.1                                                                                                                         | to build                     |
| 5. `duckroom.export()`        | Decodes once to raw pixels for faster epochs                                                                                                                                                                      | later, only if measured slow |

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
you write Python loops, and each row you touch is decoded (unless you ask for `Image(decode=False)`).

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
  image column. You save decode CPU, not bandwidth. A manifest fixes this: pay once, reuse.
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

# 1. Audit: one query over the metadata, before any decode
report = duckroom.audit(DATA, split="train")
print(report)
# rows=1034  classes={'angular_leaf_spot': 345, 'bean_rust': 348, 'healthy': 341}
# format={'jpeg': 1034}  size=85..209 KB  width=500..500
# format_null=0  width_null=0  duplicate_bytes=0  declared_ai_created=0  declared_ai_edited=0
# leakage={'train/validation': 0, 'train/test': 0, 'validation/test': 0}

# 2. Choose the rows once, save one manifest per split.
# split is required: without it one call can take train and test together.
# width >= 200 drops rows whose header duckroom cannot read, so check width_null first.
train_m = duckroom.manifest(DATA, split="train", classes=CLASSES,
                            where="width >= 200", out="beans-train.parquet")
val_m = duckroom.manifest(DATA, split="validation", classes=CLASSES,
                          out="beans-validation.parquet")
test_m = duckroom.manifest(DATA, split="test", classes=CLASSES,
                           out="beans-test.parquet")

# 3. Thin loader over the manifest
train = duckroom.dataset(train_m, size=224)
val = duckroom.dataset(val_m, size=224)
test = duckroom.dataset(test_m, size=224)   # final score only
print(train.classes)          # ['angular_leaf_spot', 'bean_rust', 'healthy'] — read from the manifest
print(len(train), train[0][0].shape)   # 1034  torch.Size([3, 224, 224])

# 4. Train: this part is plain PyTorch
model = torch.hub.load("pytorch/vision", "resnet18", weights=None, num_classes=3)
dl = torch.utils.data.DataLoader(train, batch_size=32, shuffle=True, num_workers=4)
opt = torch.optim.AdamW(model.parameters(), lr=1e-3)
for epoch in range(5):
    for images, labels in dl:          # images: float32 [32,3,224,224]
        loss = torch.nn.functional.cross_entropy(model(images), labels)
        opt.zero_grad(); loss.backward(); opt.step()
```

### The SQL under step 1 and step 2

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

- format, and the count of rows where `width IS NULL`. Two very different things give `NULL`: an
  unsupported format (WebP, HEIC) and a file that is not an image at all. **A filter like
  `width >= 200` drops both, silently.** Keep the junk rows and training breaks later; drop the
  WebP rows and you lose good images. So report the count and let the user choose. The real fix is
  to read the WebP header in the extension: the header is 30 bytes of RIFF data, no decoder needed.
- size, width and height spread: min, max, and a few buckets. This is also what aspect-ratio
  bucketing needs later.
- class balance per split.
- exact duplicate bytes, inside a split and across splits (leakage).
- images that declare themselves as AI, counted in two groups: made by AI
  (`source_type LIKE '%trainedAlgorithmicMedia'`) and only edited by AI
  (`source_type LIKE '%compositeWithTrainedAlgorithmicMedia%'`). A user who wants to drop AI images
  needs to know which group is in the data, so do not merge the counts.
- `broken_headers`: rows where the header cannot be read. This is **not** a full check: a JPEG cut
  off in the middle of the pixels still has a valid header. Call the column what it is.

## The manifest

One small parquet per split: `file`, `file_row_number`, `md5`, `width`, `height`, `size`, `label`,
`split`, `source`, `bucket`. The audit writes it, the loader reads it.

**The manifest holds no pixels.** It says which rows to read; the loader still reads the original
parquet. Without `file` and `file_row_number` the rows cannot be found again, so those two columns
are not optional.

It also carries the class names, in the parquet `KV_METADATA`: without them, `label` is only 0, 1, 2
and `train.classes` has nothing to read. The workaround works: `COPY ... (FORMAT parquet,
KV_METADATA {classes: '["a", "b"]'})` writes it, and `parquet_kv_metadata('file.parquet')` reads
it back. The value comes back as a BLOB, so cast it to `VARCHAR` and parse the JSON list.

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
- **Join on `file_row_number`, not on row order.** `WHERE file_row_number IN (...)` does not promise
  the order of the rows. Pair each blob with its label by `file_row_number`, or the labels can
  shift without any error.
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
  cannot show the value of an audit. Pick a messy dataset first: several sizes, unsupported
  formats, duplicate images, and photos with real EXIF.
- **SQL only filters on what duckroom can see.** Blurry images, wrong labels and cut-off pixels
  need the pixels. Do not promise that.
- **The loader is thin on purpose.** Batches in one query, `__getitems__`, prefetch and
  multi-worker sharding. If those take over the project, use Lance instead of building them.
- **Leakage checking is not a differentiator.** Plain SQL does it. Only byte-identical copies are
  found. The metadata and C2PA columns remain the part that is different.

## Next work

1. Find a messy dataset. Check it with SQL: `GROUP BY width, height`, count of `width IS NULL`,
   `md5` duplicates. If it is clean too, keep looking.
2. Write `audit()` on that dataset. Time it against a Python loop that opens every image with PIL
   and reads `.size`. Publish both numbers.
3. Write `manifest()`, then `dataset()`. Then the demo: small CNN, accuracy, epoch time.
4. Read the WebP header in the extension, **if** the dataset has WebP files. Otherwise leave C++
   alone.
5. Add `export()` only if the measurement says decode is the bottleneck.

## Open questions

- Class names: parse the YAML in `README.md`, or take `class_names=[...]`? Do both.
- Decoder: PIL (simple), `torchcodec` (faster, returns tensors), or a C++ decoder in the extension.
  Start with PIL.
- Leakage by hash finds exact copies. Near-duplicates (resized, re-encoded) need a perceptual hash
  and a decoder. Out of scope for v0.1.
- Detection datasets store boxes as a list per row. The loader must pass the row through without
  forcing one image. Not in v0.1.
- A `bucket` column is not enough for aspect-ratio bucketing: it also needs a batch sampler that
  reads only one bucket per batch. After v0.1.
