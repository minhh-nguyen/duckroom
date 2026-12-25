# duckroom for Python

[PyPI](https://pypi.org/project/duckroom/) ·
[DuckDB extension](https://duckdb.org/community_extensions/extensions/duckroom) ·
[GitHub](https://github.com/minhh-nguyen/duckroom) ·
[Reference](https://github.com/minhh-nguyen/duckroom/blob/main/docs/reference.md) ·
[Issues](https://github.com/minhh-nguyen/duckroom/issues)

Read photo metadata with `read_exif()`. Report what is in a local parquet image dataset, choose
images with SQL or plain Python, and read them without decoding the others.

> [!NOTE]
> HEIC files need version 0.3.0 of the DuckDB extension; with an older one they get `format = NULL`.
> If you installed the extension before, [update it](#update-the-extension).

[![Watch the video: from Parquet files to image files with index(), filter(), where(), sample(), fetch()](https://raw.githubusercontent.com/minhh-nguyen/duckroom/main/docs/demo-python.png)](https://github.com/minhh-nguyen/duckroom/blob/main/docs/demo-python.mp4)

The same steps, explained one by one, are in the
[example](https://github.com/minhh-nguyen/duckroom#example-from-parquet-files-to-image-files). The
photos are from Oxford-IIIT Pet,
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).

## Install

You need Python 3.12 or newer. In a virtual environment:

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install duckroom
```

duckroom also needs its DuckDB extension, installed once per machine:

```sh
python -c "import duckdb; duckdb.sql('INSTALL duckroom FROM community')"
```

Check that it works:

```python
import duckroom

print(duckroom.read_exif("photo.jpg").to_pylist())
```

Using [uv](https://docs.astral.sh/uv/)? A `uv venv` has no `pip`, so use `uv pip install duckroom` or
`uv add duckroom`.

| What you see | Why | What to do |
| --- | --- | --- |
| `pip: command not found` | The environment is not active, or it was made by `uv` | `source .venv/bin/activate`, or use `uv pip install` |
| `externally-managed-environment` | `pip` belongs to the system Python (Homebrew) | Make a virtual environment first, as above |
| `No matching distribution found` | Python older than 3.12 | Check `python --version` |
| `The duckroom extension is not installed` | The extension step was skipped | Run the `INSTALL` command above |

The package accepts `duckdb` 2.0.0 and 2.0.1. An extension
loads only into the exact DuckDB version it was built for, and the community extension exists for
2.0.1 only: with 2.0.0, [build it yourself](https://github.com/minhh-nguyen/duckroom/blob/main/docs/development.md)
and set `DUCKROOM_EXTENSION` to the path of the built file.

### Update the extension

`pip install --upgrade duckroom` does not update the extension: DuckDB keeps the version you installed
first. This updates it and prints its version:

```sh
python -c "import duckdb; duckdb.sql('UPDATE EXTENSIONS (duckroom)'); print(duckdb.sql(\"SELECT extension_version FROM duckdb_extensions() WHERE extension_name = 'duckroom'\"))"
```

The examples below read the Oxford-IIIT Pet dataset. To get the same files:

```sh
pip install huggingface_hub
hf download timm/oxford-iiit-pet --repo-type dataset --local-dir pet
```

This writes `pet/data/train-00000-of-00001.parquet` and `pet/data/test-00000-of-00001.parquet`.

## `read_exif()`

```python
import duckroom

photos = duckroom.read_exif("~/Pictures/**/*")
print(photos.sort_by("taken_at").select(["filename", "device", "taken_at"]).to_pylist()[:3])
```

`read_exif()` takes a file, a folder pattern or a glob, and returns a `pyarrow.Table` with one row
per file: `filename`, `size` and the metadata columns. It reads only the file headers, so a file
that is not a JPEG, PNG or HEIC gets `format = NULL`. The columns are the ones of the SQL function, in
[docs/reference.md](https://github.com/minhh-nguyen/duckroom/blob/main/docs/reference.md#read_exif).

- Rows come in no fixed order: sort the table when the order matters.
- A pattern that matches no file raises `duckdb.IOException`.
- It needs the extension, and opens its own connection like `audit()`.
- The table is cached per pattern for this process: later calls with the same path or glob
  return the same table without reading the headers again. A file that was added, removed, or
  changed in size or modification time makes the next call read again. Remote patterns
  (`s3://`, `https://`) are never cached.

## `audit()`

```python
import duckroom

print(duckroom.audit("pet/data", split="train"))
```

The report has one field per line of that output:

```python
report = duckroom.audit("pet/data", split="train")
print(report.rows)     # 3680
print(report.formats)  # {'jpeg': 3677, 'png': 3}
print(report.width)    # 114..3264 (median 500)
```

`audit()` takes a folder of parquet files, a glob or one file. The split is read from the file name
(`train-00000-of-00001.parquet`), and the class names from the metadata that the Hugging Face
`datasets` library stores in the file. Pass `image=`, `label=` or `classes=` to override them.

What it does not tell you:

- `format_null` counts every image that is not a JPEG, PNG or HEIC. It can be a good WebP or a broken file.
- An image cut off in the middle of its pixels has a valid header, so it is not reported.
- `duplicates` and `leakage` find byte-identical copies only, not resized or re-encoded ones.
- `declared_ai_*` counts labels that the files declare. It does not detect AI images.

## `index()`

```python
images = duckroom.index("pet/data")
```

`index()` scans the original parquet files once and returns an in-memory `Selection`: a
`pyarrow.Table` with one row per image plus the paths of the original files. The table has
`id`, `file`, `split`, the label column (if there is one), `size`, `md5`, `width`, `height`, `format`,
`device` and `source_type`. Five more columns say where the image lies in its original file:
`codec`, `read_offset`, `read_length`, `raw_length` and `skip`. It keeps no image bytes, and it writes
no file to disk. Every split goes into the same index.

Pass `image=`, `label=` or `classes=` when the columns or class names found automatically are wrong.

- The index lives in memory for this process. The first call for a path scans the original files
  once; later calls with the same path and options return the cached `Selection` without scanning
  again, until a file is added, removed, or changed in size or modification time. There is no
  `out=` and no `open()`.
- The original files are recorded by absolute path. Reading an image from a file that changed
  after it was indexed is an error: call `index()` again. A change that keeps both the size and
  the modification time is not noticed.
- The table is a normal Arrow table, so SQL can query it by registering it in DuckDB:

```python
import duckdb

con = duckdb.connect()
con.register("images", images.table)
con.sql("SELECT format, count(*) FROM images GROUP BY format").show()
```

## Selection

```python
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

One example of each, on Oxford-IIIT Pet (both splits, 7349 images); the comments are the output:

```python
images = duckroom.index("pet/data")

# filter(): every condition must hold
train = images.filter(split="train", min_width=256, min_height=256)
print(len(train))                                  # 3153
print(len(images.filter(label="basset_hound")))    # 200, a class name
print(len(images.filter(label=3)))                 # 200, the same class by number
print(len(images.filter(min_size=100_000)))        # 4223, in bytes
print(len(images.filter(format="jpeg")))           # 7345

# where(): a SQL condition
print(len(images.where("width > 2 * height")))     # 8

# drop_duplicates(): Pet has no byte-identical copies
print(len(images.drop_duplicates()))               # 7349

# sample(): the same seed gives the same images
chosen = train.sample(3, seed=0)
print(chosen)                                      # Selection(3 images)
print(chosen.ids)                                  # (5495, 5667, 7296)
print(chosen.labels)                               # [13, 2, 13]

# fetch(), [] and len(): positions count inside the selection
print([len(b) for b in chosen.fetch([0, 2])])      # [90674, 123668]
print(len(chosen[0]), len(chosen[-1]))             # 90674 123668
print(len(chosen))                                 # 3
```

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
- `filter()` compares values directly with the Arrow columns; it never puts them into SQL text.
- An image that is `NULL` in the original files raises an error when it is read.

**Any parquet compression works; fast random reads need Snappy or uncompressed files.** For these,
the in-memory index holds the place of each image, and `fetch()` reads only the bytes around it from
the original file. `read_offset` is `NULL` in the index for an image that cannot be read this way,
for example in a zstd file. Such an image is read through DuckDB, which returns the same bytes but
is slower. `codec` says how the bytes of each image are compressed; it can differ inside one file,
because a writer may store one page uncompressed when compression does not shrink it.

On the three datasets below, every image read this way was byte-identical to the one DuckDB reads.

| Dataset                 | Images | Original files |
| ----------------------- | ------ | -------------- |
| Oxford-IIIT Pet, train  | 3680   | 378 MB         |
| CIFAR-10, train         | 50,000 | 120 MB         |
| ImageNet-1k, two shards | 8716   | 1.00 GB        |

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
| duckroom                   | 1912 (1903–1968)      | 0.58 s          | 0                 |
| `load_dataset()`           | 1982 (1935–1990)      | 0.93 s          | 378 MB            |
| Every image in a list, RAM | 1966 (1953–1969)      | 0.34 s          | 0                 |

Median of 3 epochs; preparing and cleaning were timed once. Apple M5, 10 cores, 24 GiB RAM, Python
3.15.2, `datasets` 5.2.0, DuckDB 2.0.1. The duckroom numbers were measured with the earlier on-disk
index; the current in-memory index writes nothing.

**This is one measurement on one machine, and the script that made it is not in this repository.**
Treat the speeds as a rough guide, not a result you can rerun. Only the last column is easy to check
yourself: duckroom writes no files; compare the cache folder that `load_dataset()` writes.

- duckroom is about as fast here, not faster. What it saves is the second copy of the dataset.
- `load_dataset(streaming=True)` writes no copy either, but it shuffles only roughly and cannot read
  the image at a given position.
- A dataset larger than the RAM is **not measured yet**.

## Development

Running the tests and the benchmark needs a local build of the extension. See
[python/DEVELOPMENT.md](https://github.com/minhh-nguyen/duckroom/blob/main/python/DEVELOPMENT.md).
