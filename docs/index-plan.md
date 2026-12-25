# Plan: `duckroom.index()`

> **Update 2026-12-20:** the index is now an in-memory `pyarrow.Table`. `duckroom.index()` returns a
> `Selection` directly; `out=` and `open()` were removed. It is cached per path for the process and
> built again when a file is added, removed, or changed in size or modification time; `fetch()` on
> an older `Selection` then raises an error. The measurements below were taken when the
> index was a parquet file. See [python/README.md](../python/README.md) and
> [python/benchmark/](../python/benchmark/README.md) for the current API and comparison.

Decided on 2026-12-15. This replaces the earlier "`optimize()` first" plan. `optimize()` was removed on 2026-12-15 (see below).

## Goal

Filter images with SQL and read any image at random from the **original** parquet files, without a
second copy of the dataset. The only new file is a small index.

Why not `optimize()`: it writes every image again, so the dataset takes twice the disk. In return a
whole epoch with decoding was only 1.1 to 1.3 times faster on large images, and not faster on small
ones. On 2026-12-15 `optimize()` was removed: on Pet, a random epoch of 3680 images in batches of 32
read 59 ms through the index (page seek), 308 ms through `optimize()` files and 1828 ms through
the original files with DuckDB, and `optimize()` needs 1-17% more disk and a rewrite.

## Decisions

- Write it in **Python first**. Move a step to C++ only when a measurement on ImageNet shows that the
  step is too slow. The API does not change, and both versions must write the same index.
- Published numbers come only from datasets that papers use: **CIFAR-10, Oxford-IIIT Pet and
  ImageNet-1k**. ImageNet-1k has 294 train shards on the Hub; the two in `data/`
  (`train-00000-of-00294.parquet`, `train-00001-of-00294.parquet`) hold 8,716 images and 1,000
  classes, with image column `image.bytes` and label column `label`. beans is for testing only.
- Minh writes the code. Claude explains, reviews and measures.

## How it works

A parquet writer compresses many images together in one page (up to 14.6 MB on beans), so reading one
image means decompressing the whole page. But the C++ Snappy library compresses in independent
fragments: every 64 KiB of raw data is compressed on its own. If we know where each fragment starts,
we can begin in the middle of a page.

To read one image at raw position `start`, with `size` bytes:

1. First fragment: `start // 65536`. Last fragment: `(start + size - 1) // 65536`.
2. Read the compressed bytes of these fragments from the original file.
3. Put the raw length in front (a Snappy block starts with it, as a varint) and decompress.
4. Cut the image out of the result.

### Prototype result, 2026-12-15

Every image was byte-identical to what DuckDB reads. All pages of these four files could be indexed.

| Dataset       | Images | Index size      | Batch of 32: DuckDB | Batch of 32: index |
| ------------- | ------ | --------------- | ------------------- | ------------------ |
| beans         | 1034   | 40 KB (0.03%)   | 10.2 ms             | 0.94 ms            |
| Pet           | 3680   | 133 KB (0.04%)  | 18.0 ms             | 1.10 ms            |
| CIFAR-10      | 50,000 | 1383 KB (1.16%) | 6.3 ms              | 0.27 ms            |

Do not publish these times: another benchmark was running, and the index was read by plain Python
while DuckDB ran a SQL query.

## The API

Many machine learning engineers do not write SQL, so every common task has a plain Python method. SQL
stays available for the rest.

```python
images = duckroom.index("pet/data")

train = images.filter(min_width=256, min_height=256).drop_duplicates()
photos = duckroom.dataset(train, transform=transform)

len(train)              # number of images left
train[0]                # the bytes of the first image left
train.ids               # their ids in the original dataset
train.labels            # their labels, in the same order
image, label = photos[0]  # PIL RGB image after transform, and its label
```

| Method or function                   | What it does                                                                   |
| ------------------------------------- | ------------------------------------------------------------------------------ |
| `filter(...)`                        | Keep the images that meet all conditions                                       |
| `drop_duplicates()`                  | Keep the first of several byte-identical images                                |
| `sample(n, seed=0)`                  | Choose `n` random images, the same ones for the same seed                      |
| `where("width > 2 * height")`        | The same as `filter`, with a SQL condition on the index columns                |
| `fetch([0, 5, 9])`                   | The bytes of several images, in this order                                     |
| `duckroom.dataset(images, transform)` | A PyTorch-style dataset: `(PIL RGB image, label)` per position; labels read once |

Conditions of `filter()`: `split`, `label`, `min_width`, `min_height`, `min_size`, `format`,
`device`. Start with these; add one only when a user needs it. `exclude_declared_ai` is planned but
not written yet.

Rules:

- Every method returns a new selection of the same type and changes nothing, so calls can be chained.
- `train[i]` and `fetch()` count **inside the selection**. `train.ids` gives the original ids.
- `label` accepts the class name (`"Abyssinian"`) or its number. `source.py` already reads the names.
- An unknown column, label or format is an error that lists the valid ones, never an empty result.
- An image without a readable width does not pass `min_width`.
- Values go to DuckDB as query parameters, never pasted into the SQL text. `where()` is SQL by design,
  so it must not receive text from strangers.

### The same job, without and with duckroom

The job: train on the Pet images that are at least 256 px wide and high.

**Original** (Hugging Face `datasets`, no duckroom):

```python
from datasets import load_dataset
from torch.utils.data import Dataset

ds = load_dataset("parquet", data_files="pet/data/train-*.parquet", split="train")
# The size is only known after decoding, so this decodes every image once.
ds = ds.filter(lambda row: row["image"].width >= 256 and row["image"].height >= 256)


class Photos(Dataset):
    def __init__(self, ds, transform):
        self.ds, self.transform = ds, transform

    def __len__(self):
        return len(self.ds)

    def __getitem__(self, i):
        row = self.ds[i]  # decoded by `datasets` into a PIL image
        return self.transform(row["image"].convert("RGB")), row["label"]
```

**Target** (duckroom; the lines marked `# duckroom` are where it is used):

```python
import duckroom

images = duckroom.index("pet/data")                                  # duckroom, one scan
train = images.filter(split="train", min_width=256, min_height=256)  # duckroom, no decoding
photos = duckroom.dataset(train, transform=transform)                # duckroom: decode + label

image, label = photos[0]
```

`photos[0]` is a pair: a PIL RGB image after `transform`, and its label. A `DataLoader` can use
`photos` directly.

| Step           | Original                                       | With duckroom                                                    |
| -------------- | ---------------------------------------------- | ---------------------------------------------------------------- |
| Filter by size | Decode every image to read its size            | Read two columns of the index; no image is decoded               |
| Extra disk     | `load_dataset` writes its own Arrow cache      | No extra disk (in-memory index)                                  |
| Read image `i` | Done by `datasets`, already decoded            | `photos[i]` returns a PIL RGB image and its label                |
| Labels         | `row["label"]`                                 | `photos.labels`                                                  |
| Several runs   | The filter runs again unless `datasets` caches | `index()` once; `filter()` is quick                              |

Step 0 measured the claims in the rows "Filter by size", "Extra disk" and "Several runs" (see below).
`Selection.labels`, `Selection[i]` and `duckroom.dataset()` exist, and `fetch()` uses the fast read
path since 2026-12-15. At the time of this plan the index was a normal parquet file, so SQL on it
worked in plain DuckDB, without the extension; now it is an in-memory Arrow table that can be
registered in DuckDB the same way.

## The index table

When this plan was written, the index was a parquet file; it is now an in-memory Arrow table.
One row per image, in the order of the original rows.

| Column                                               | Meaning                                             |
| ---------------------------------------------------- | --------------------------------------------------- |
| `id`                                                 | Row number over all files, from 0                   |
| `file`                                               | Number of the original file, see the metadata below |
| `read_offset`, `read_length`                         | Which bytes to read from the original file          |
| `raw_length`                                         | Size of these bytes after decompression             |
| `skip`                                               | Where the image starts in the decompressed bytes    |
| `size`                                               | Size of the image in bytes                          |
| `md5`                                                | Checksum of the image                               |
| `width`, `height`, `format`, `device`, `source_type` | From `image_metadata()`                             |
| label and other small columns                        | Copied from the original                            |

When the index was a parquet file, its metadata held the format version, codec, and for each
original file its path (relative to the index), size and a checksum of its footer; `open()` stopped
with an error if one of them no longer matched.

Measured on 2026-12-15, with every image byte-identical to DuckDB's, also through a `DataLoader` with
8 workers:

| Dataset           | Images | Index size        | Images without a place |
| ----------------- | ------ | ----------------- | ---------------------- |
| Pet               | 3680   | 131 KB (0.035%)   | 0                      |
| CIFAR-10          | 50,000 | 1263 KB (1.055%)  | 0                      |
| ImageNet, 2 files | 8716   | 341 KB (0.034%)   | 0                      |

## Steps

### 0. Is it worth building? (Claude measures)

Compare the prototype with `load_dataset()` from Hugging Face on Pet and CIFAR-10: preparation time,
extra disk, random read time, and a whole epoch with decoding. Run it on a machine with no other work.

- **Go on** if random reads are about as fast and the extra disk is much smaller.
- **Stop and think** if reads are clearly slower.

#### Step 0 result, 2026-12-15

Machine: Apple M5, 10 cores, 24 GiB RAM; one process; files in the OS page cache; Python 3.15.2,
DuckDB 2.0.1, pyarrow 26.0.1, Pillow 13.0.0, datasets 5.2.0. Median of 3 runs (5 for single and batch
reads). Train split: Pet 3680 rows (377.6 MB), CIFAR-10 50,000 rows (119.7 MB). The prototype was
rebuilt for this test: plain Python reads the Snappy fragments of dictionary pages with `os.pread` and
`pyarrow.Codec`. The index is what `duckroom.index()` writes now (metadata columns only). Every image
read by the prototype was byte-identical (md5) to DuckDB's: 3680 and 50,000 images, 0 mismatches.

| Measurement                          | Pet: `load_dataset` | Pet: index | CIFAR-10: `load_dataset` | CIFAR-10: index |
| ------------------------------------ | ------------------- | ---------- | ------------------------ | --------------- |
| Preparation time                     | 564 ms              | 95 ms      | 201 ms                   | 108 ms          |
| Extra disk                           | 378.2 MB            | 105 KB     | 114.0 MB                 | 1.10 MB         |
| Filter by width and height           | 2.73 s              | 15.5 ms    | 1.53 s                   | 42.4 ms         |
| One random image                     | 0.68 ms             | 0.021 ms   | 0.040 ms                 | 0.0073 ms       |
| Batch of 32 random images            | 23.7 ms             | 0.67 ms    | 1.25 ms                  | 0.20 ms         |
| Random epoch, read without decoding  | 2.73 s              | 0.083 s    | 2.03 s                   | 0.34 s          |
| Random epoch, decode and resize 224  | 5.05 s              | 5.02 s     | 9.06 s                   | 8.64 s          |

Notes:

- "Preparation time" is `load_dataset()` with a fresh cache against `index()` writing a new file.
- "Extra disk" is the Arrow cache written by `load_dataset()` (100% and 95% of the original file)
  against the index file (0.03% and 0.92% of the original file). The index has no read columns yet;
  they will add a little, more on CIFAR-10 (50,000 rows).
- "Filter by width and height": Pet asks for 256x256 and keeps 3153 of 3680 rows; the index time is
  `open()` plus `filter()`. CIFAR-10 images are all 32x32, so its filter keeps all 50,000 rows and
  only measures the pass over every row. A second identical `datasets` filter call ran again at full
  cost in this test (2.69 s on Pet, 1.52 s on CIFAR-10).
- `load_dataset()` returns a PIL image; the prototype returns the image bytes.

Decision: **Go on**. Random reads are 6 to 33 times faster with the index, and the extra disk is
about 100 to 1000 times smaller. A whole epoch with decoding takes almost the same time, because
decoding is most of it. Do not promise faster training.

### A. The simple API: `duckroom/selection.py`

This part needs only the metadata columns, so it does **not** depend on step 0 or on steps 1 to 3.

1. `index()` writes the metadata columns only, without image positions.
2. `open()`, `filter()`, `drop_duplicates()`, `sample()`, `where()`, `ids`, `labels`.
3. `train[i]` and `fetch()` read through DuckDB from the original files. This is slow, but correct.

Steps 1 to 5 (done on 2026-12-15, in `duckroom/pages.py`) replace only the reading inside `fetch()`.
The user's code stays the same, and the slow version is the answer to test the fast one against.

Done when: each method gives the same ids as the SQL query written by hand, on Pet and CIFAR-10, and
every error case above has a test.

### 1. Page headers: `duckroom/pages.py`

Input: a parquet file and the image column. Output: every page with its type, data offset, compressed
size and raw size. Page headers use the Thrift compact protocol. `pq.read_metadata()` gives the start
of a column chunk, not of its pages.

Done when: for each column chunk, headers plus data add up to `total_compressed_size`.

### 2. Snappy fragments

Walk the Snappy tags of a page and note the file offset at every 64 KiB of raw data. If a copy reaches
back over a fragment border, or an element crosses one, the page is not indexable this way.

Done when: every fragment decompresses alone, and together they equal the whole page.

### 3. Find the images in a page

A PLAIN value is a 4-byte length, then the bytes. Two places hold images: **dictionary pages** (most
images in our files are there) and PLAIN data pages. A v1 data page starts with definition levels,
which must be skipped. A v2 data page keeps its levels uncompressed before the values (the header
gives their length), and a writer may store the whole page uncompressed. To match a row with its image, compare md5 values: DuckDB gives the md5 of each
row, so the dictionary indices do not have to be decoded.

Done when: every non-null row has a position.

### 4. Write the index

Reuse `source.py` (columns, split) and from the old `optimize.py` the ids over several shards, the temporary
file and the refusal to overwrite.

Add the positions to the index from step A.

Done when: the index opens in plain DuckDB, and two runs give the same rows.

### 5. `open()` and `fetch()`

Read with `os.pread`, decompress with `pyarrow.Codec`. The object must survive pickling, because
PyTorch sends it to worker processes: keep only paths, and open the files in each worker.

Done when: every image of CIFAR-10 and Pet is byte-identical to DuckDB's, also with
`DataLoader(num_workers=8)`.

### 6. Other files

| Case                                      | Behaviour                          |
| ----------------------------------------- | ---------------------------------- |
| Not compressed                            | Read the image bytes directly      |
| zstd, gzip, or a Snappy page from step 2  | Read through DuckDB                |
| Original file changed or missing          | Error that names the file          |
| Image is NULL                             | Keep the row, no position          |
| Damaged page header                       | Error, never wrong bytes           |
| Encrypted file, list of images in one row | Error: not supported               |

### 7. Benchmark

Add the layout "original + index" and `load_dataset()`, and a column for extra disk. Keep only the
three official datasets in `run_all.sh`. Then run ImageNet: its columns and classes are known
(`image.bytes`, `label`, 1,000 classes, 294 train shards); check its codec first.

### 8. C++, only if step 7 asks for it

Add a table function to the extension and call it from `index()`. Check every offset against the
buffer size. The Python version is the reference. The first C++ piece is in place: the scalar
function `read_varint(blob, offset)` and its `ReadVarint` / `ZigzagDecode` helpers in
`src/parquet_pages.cpp`.

For SQL users, `parquet_image_locations()` now finds the places in C++. `index()` does not call it yet.

## Risks

- `load_dataset()` may be good enough for most users. Step 0 answers this.
- Decoding takes most of an epoch, so training may not get faster. Do not promise that it does.
- ImageNet may not use Snappy. Then each read needs a whole page.
- The 64 KiB fragments are how the C++ Snappy library works, not a rule of the format. Step 2 checks
  every page, so another writer makes reads slower, not wrong.
- On cloud storage each image can be one request. Not measured.
- New or not? Spotify's RAP also indexes existing parquet files, but reads whole pages when a file was
  not prepared. No tool found that starts inside a Snappy page, after a short search only.
