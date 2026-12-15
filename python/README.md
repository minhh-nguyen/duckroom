# duckroom for Python

Report what is in a local parquet image dataset, choose images with SQL or plain Python, and read
them without decoding the others. This is an early version, and it is not on PyPI yet.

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

## `optimize()`

```python
result = duckroom.optimize("beans/data", split="train", out="beans-opt")
print(result.files)  # ['beans-opt/train-00000-of-00001.parquet']
```

`optimize()` writes new parquet files and only reads the input. The image bytes stay the same. Each
image gets its own page, with a page index, and the files gain the columns `id`, `width`, `height`,
`format`, `size`, `md5`, `device` and `source_type`. So a filter on `width` does not read the images,
and `WHERE id IN (...)` can fetch a few images without the whole row group.

- It writes one split per call. Several splits can share one `out` folder.
- It stops with an error if `out` already has files of that split; it never overwrites them.
- It stops with an error if the input already has a column with one of the new names.
- The new files are about the size of the input (1–17% larger in our runs), so the dataset takes
  about twice the disk if the original stays.

## `index()`

```python
path = duckroom.index("pet/data", out="pet.index.parquet")
```

`index()` writes one small parquet file with one row per image: `id`, `file`, `split`, the label
column (if there is one), `size`, `md5`, `width`, `height`, `format`, `device` and `source_type`. It
keeps no image bytes. It reads the original files only, and every split goes into the same index.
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

**Reading is slow in this version.** `images[i]`, `fetch()` and `dataset()` read through DuckDB from
the original files. They return the right data, but DuckDB reads a whole row group to get one image.
`dataset` reuses one DuckDB connection per process and drops it when pickled, so a `DataLoader`
worker opens its own connection. `dataset.__getitems__(positions)` (used by a batched `DataLoader`)
reads the whole batch in one query. `Selection.fetch()` uses one thread, so workers do not fight
for the cores. A faster path that reads only the needed page is the next step; see
`docs/index-plan.md`.

## `dataset()`

```python
train = duckroom.dataset(images, transform=transform)  # transform may be None
image, label = train[0]  # a PIL RGB image (or the transform result), and its label
```

`dataset()` wraps a selection in a PyTorch-style dataset with `__len__`, `__getitem__` and
`__getitems__` (one query for a batch of images). It reads the labels once and keeps them in memory.
Images are decoded with Pillow (`Image.open(...).convert("RGB")`) when they are accessed. Each
process opens one DuckDB connection lazily and reuses it; the connection is dropped when the dataset
is pickled, so a `DataLoader` can send it to worker processes. `transform` is any callable that
takes a PIL image; if the index has no label column, `dataset()` stops with an error.

```python
from torch.utils.data import DataLoader

loader = DataLoader(train, batch_size=32, num_workers=4)
```

`dataset()` is a shortcut for the usual PIL decode, so it is not faster by itself: use a
`DataLoader` with several workers to decode images in parallel.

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

The test files are `test_audit.py`, `test_dataset.py`, `test_index.py`, `test_optimize.py` and
`test_selection.py`.
Tests that use Pet or CIFAR-10 are skipped when the dataset is not downloaded in `data/`.
