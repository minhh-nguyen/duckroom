# duckroom for Python

Read photo metadata with `read_exif()`. Report what is in a local parquet image dataset, choose
images with SQL or plain Python, and read them without decoding the others.

## `read_exif()`

```python
import duckroom

photos = duckroom.read_exif("~/Pictures/**/*")
print(photos.sort_by("taken_at").select(["filename", "device", "taken_at"]).to_pylist()[:3])
```

`read_exif()` takes a file, a folder pattern or a glob, and returns a `pyarrow.Table` with one row
per file: `filename`, `size` and the metadata columns. It reads only the file headers, so a file
that is not a JPEG or PNG gets `format = NULL`. The columns are the ones of the SQL function, in
[docs/reference.md](../docs/reference.md#read_exif).

- Rows come in no fixed order: sort the table when the order matters.
- A pattern that matches no file raises `duckdb.IOException`.
- It needs the extension, and opens its own connection like `audit()`.

## `audit()`

```python
import duckroom

print(duckroom.audit("beans/data", split="train"))
```

`audit()` takes a folder of parquet files, a glob or one file. The split is read from the file name
(`train-00000-of-00001.parquet`), and the class names from the metadata that the Hugging Face
`datasets` library stores in the file. Pass `image=`, `label=` or `classes=` to override them.

What it does not tell you:

- `format_null` counts every image that is not a JPEG or PNG. It can be a good WebP or a broken file.
- An image cut off in the middle of its pixels has a valid header, so it is not reported.
- `duplicates` and `leakage` find byte-identical copies only, not resized or re-encoded ones.
- `declared_ai_*` counts labels that the files declare. It does not detect AI images.

## `index()`

```python
path = duckroom.index("pet/data", out="pet.index.parquet")
```

`index()` writes one small parquet file with one row per image: `id`, `file`, `split`, the label
column (if there is one), `size`, `md5`, `width`, `height`, `format`, `device` and `source_type`.
Four more columns say where the image lies in its original file: `read_offset`, `read_length`,
`raw_length` and `skip`. The index keeps no image bytes. `index()` only reads the original files, and
every split goes into the same index. Run it once, then `open()` the saved file each time.

| Dataset                 | Images | Original files | Index   |
| ----------------------- | ------ | -------------- | ------- |
| Oxford-IIIT Pet, train  | 3680   | 378 MB         | 131 KB  |
| CIFAR-10, train         | 50,000 | 120 MB         | 1.26 MB |
| ImageNet-1k, two shards | 8716   | 1.00 GB        | 341 KB  |

Pass `image=`, `label=` or `classes=` when the columns or class names found automatically are wrong.

- `out` must not exist yet; the call stops with an error instead of overwriting it.
- The original files are recorded by path (relative to the index), size and a checksum of their
  footer. `open()` stops with an error if one of them is missing or changed.
- The index is a normal parquet file, so plain SQL works on it without the extension:

```sql
SELECT format, count(*) FROM read_parquet('pet.index.parquet') GROUP BY format;
```

## `open()`

```python
images = duckroom.open("pet.index.parquet")

train = images.filter(split="train", min_width=256, min_height=256)
print(len(train))     # number of images left
print(train.ids)      # their ids in the original dataset, sorted
print(train.labels)   # their labels, in the same order
print(train[0])       # the bytes of the first image left
```

| Method or property            | What it does                                                    |
| ----------------------------- | --------------------------------------------------------------- |
| `filter(...)`                 | Keep the images that meet every condition given                 |
| `where("width > 2 * height")` | The same as `filter`, with a SQL condition on the index columns |
| `drop_duplicates()`           | Keep the first of several byte-identical images (same `md5`)    |
| `sample(n, seed=0)`           | Choose `n` random images; the same seed gives the same images   |
| `fetch([0, 5, 9])`            | The bytes of several images, at these positions, in this order  |
| `len(images)`                 | Number of images left                                           |
| `images[0]`                   | The bytes of one image; a negative position counts from the end |
| `images.ids`                  | Ids in the original dataset, sorted                             |
| `images.labels`               | Labels, in the same order as `ids`; read once and cached        |

Conditions of `filter()`: `split`, `label`, `min_width`, `min_height`, `min_size`, `format`,
`device`. `label` takes a class name or its number.

- Every call returns a new selection and leaves the old one unchanged, so calls can be chained.
- The index counts **inside** the selection: `train[0]` is the first image left, and `train.ids[0]`
  is its id in the original dataset.
- An unknown split or label, or a class number outside the classes, is an error that lists the valid
  values. It is never an empty result.
- An image without a readable width does not pass `min_width`, and one without a height does not pass
  `min_height`.
- `where()` puts its text into the query as it is. Never pass text from strangers.
- Values given to `filter()` go to DuckDB as query parameters, never into the SQL text.
- An image that is `NULL` in the original files raises an error when it is read.

**Any parquet compression works; fast random reads need Snappy or uncompressed files.** For these,
the index holds the place of each image, and `fetch()` reads only the bytes around it from the
original file. `read_offset` is `NULL` in the index for an image that cannot be read this way, for
example in a zstd file. Such an image is read through DuckDB, which returns the same bytes but is
slower. An index from an older duckroom version must be written again.

On the three datasets above, every image read this way was byte-identical to the one DuckDB reads.

## `dataset()`

```python
train = duckroom.dataset(images, transform=transform)  # transform may be None
image, label = train[0]  # a PIL RGB image (or the transform result), and its label
```

`dataset()` wraps a selection in a PyTorch-style dataset with `__len__`, `__getitem__` and
`__getitems__` (a whole batch in one call). It reads the labels and the places of the images once and
keeps them in memory. Images are decoded with Pillow (`Image.open(...).convert("RGB")`) when they are
accessed. A `DataLoader` can send the dataset to worker processes. Each process opens one DuckDB
connection when it first reads an image; it is used only for images that have no place in the index.
`transform` is any callable that takes a PIL image; if the index has no label column, `dataset()`
stops with an error.

```python
from torch.utils.data import DataLoader

loader = DataLoader(train, batch_size=32, num_workers=4)
```

Use several workers: decoding takes most of the time, and duckroom does not make it faster.

### Compared with `load_dataset()`

Oxford-IIIT Pet, train split, files already in memory: keep the images with `size` >= median, drop
exact duplicates, then read the 1841 images left in random order through a `DataLoader` with 4
workers, with decoding and a resize to 224x224.

| Reader                     | Images/s (min to max) | Prepare + clean | New files on disk |
| -------------------------- | --------------------- | --------------- | ----------------- |
| duckroom                   | 1912 (1903–1968)      | 0.58 s          | 0.13 MB           |
| `load_dataset()`           | 1982 (1935–1990)      | 0.93 s          | 378 MB            |
| Every image in a list, RAM | 1966 (1953–1969)      | 0.34 s          | 0                 |

Median of 3 epochs; preparing and cleaning were timed once. Apple M5, 10 cores, 24 GiB RAM, Python
3.15.2, `datasets` 5.2.0, DuckDB 2.0.1.

**This is one measurement on one machine, and the script that made it is not in this repository.**
Treat the speeds as a rough guide, not a result you can rerun. Only the last column is easy to check
yourself: compare the size of the index file with the cache folder that `load_dataset()` writes.

- duckroom is about as fast here, not faster. What it saves is the second copy of the dataset.
- `load_dataset(streaming=True)` writes no copy either, but it shuffles only roughly and cannot read
  the image at a given position.
- A dataset larger than the RAM is **not measured yet**.

## Setup

duckroom needs DuckDB v2.0.1 and the extension, installed once:

```sql
INSTALL duckroom FROM community;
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

The test files are `test_audit.py`, `test_dataset.py`, `test_index.py`, `test_pages.py`,
`test_read_exif.py` and `test_selection.py`.
Tests that use Pet or CIFAR-10 are skipped when the dataset is not downloaded in `data/`.
