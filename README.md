<div align="center">

# duckroom

**Query image metadata with SQL, straight from a folder of files.**

[![PyPI](https://img.shields.io/pypi/v/duckroom?label=PyPI)](https://pypi.org/project/duckroom/)
[![DuckDB community extension](https://img.shields.io/badge/DuckDB-community%20extension-fff000?logo=duckdb&logoColor=black)](https://duckdb.org/community_extensions/extensions/duckroom)
[![Unit tests](https://github.com/minhh-nguyen/duckroom/actions/workflows/UnitTests.yml/badge.svg?branch=main)](https://github.com/minhh-nguyen/duckroom/actions/workflows/UnitTests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[PyPI](https://pypi.org/project/duckroom/) ·
[DuckDB extension](https://duckdb.org/community_extensions/extensions/duckroom) ·
[Reference](docs/reference.md) ·
[Python guide](python/README.md) ·
[Issues](https://github.com/minhh-nguyen/duckroom/issues)

</div>

duckroom is a DuckDB extension, with a companion Python package. It reads camera and lens, capture
settings, time and place, size, title and keywords, the program that wrote the file, and whether the
file says it was made with AI or carries Content Credentials (C2PA).

[![Watch the video: index() indexes the Oxford-IIIT Pet dataset, filter() and where() query it for Basset Hounds, sample() and fetch() read four of them, and the four photos are saved and shown](docs/demo-python.png)](docs/demo-python.mp4)

> [!NOTE]
> Early, work-in-progress project. It reads JPEG, PNG and HEIC files and the fields in the
> [reference](docs/reference.md). See [Limitations](docs/reference.md#limitations).

## Contents

- [Install](#install)
- [Example](#example-from-parquet-files-to-image-files)
- [Quick start](#quick-start)
- [Functions](#functions)
- [Python package](#python-package-image-datasets-in-parquet)
- [Documentation](#documentation)
- [Contributing](#contributing)
- [License](#license)

## Install

**In SQL.** With DuckDB v2.0.1 (an extension loads only into the exact version it was built for):

```sql
INSTALL duckroom FROM community;
LOAD duckroom;
```

**In Python.** Python 3.12 or newer, in a virtual environment. The package needs the same extension,
installed once:

```sh
pip install duckroom
python -c "import duckdb; duckdb.sql('INSTALL duckroom FROM community')"
```

More steps and fixes for common errors are in [python/README.md](python/README.md#install).

The community release (0.1.0) has `read_exif` and `image_metadata` only, and reads JPEG and PNG
files. For HEIC, `read_varint`, `read_parquet_image` and `parquet_image_locations`, build the
extension yourself: see [development.md](docs/development.md).

## Example: from Parquet files to image files

A dataset from the Hugging Face Hub keeps its images inside Parquet files. Suppose you want to look
at a few Basset Hound photos of [Oxford-IIIT Pet](https://huggingface.co/datasets/timm/oxford-iiit-pet),
without unpacking the dataset. Get the files once:

```sh
pip install duckroom huggingface_hub
python -c "import duckdb; duckdb.sql('INSTALL duckroom FROM community')"
hf download timm/oxford-iiit-pet --repo-type dataset --local-dir pet
```

**1. Index.** One scan builds a table in memory with one row per image: its class, size, `md5` and
where its bytes lie. No image is copied.

```python
import duckroom

images = duckroom.index("pet/data")
print(images)    # Selection(7349 images)
```

**2. Query.** `filter()` takes plain values and `where()` takes a SQL condition. Both read only the
index.

```python
hounds = images.filter(label="basset_hound", min_width=400)
hounds = hounds.where("width > height")
print(hounds)    # Selection(141 images)
```

**3. Get the images out.** `fetch()` returns the bytes of the images you choose, read from the
original files. The bytes are the stored JPEG or PNG, so saving them gives a normal image file.

```python
from pathlib import Path

picked = hounds.sample(4, seed=0)    # the same four for the same seed
for id, data in zip(picked.ids, picked.fetch([0, 1, 2, 3])):
    Path(f"hound-{id}.jpg").write_bytes(data)
# hound-678.jpg  hound-3854.jpg  hound-5391.jpg  hound-5851.jpg
```

The [video above](docs/demo-python.mp4) runs these steps; [docs/demo_python.py](docs/demo_python.py) records it. The photos in
it are from Oxford-IIIT Pet (Parkhi et al.),
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), cropped to thumbnails.

## Quick start

```sql
SELECT filename, device FROM read_exif('~/Pictures/**/*.jpg') WHERE device = 'iPhone 11';

-- Which images in my downloads declare that they were made with AI?
SELECT filename, source_type FROM read_exif('~/Downloads/**/*')
WHERE source_type ILIKE '%trainedAlgorithmicMedia';
```

These labels are what a file declares about itself. duckroom does not detect AI images; see
[provenance.md](docs/provenance.md).

![duckroom in the DuckDB shell on the test images: read_exif lists files with format and size; camera, lens and capture time; AI source labels and C2PA; image_metadata on images stored in a Parquet file; read_varint reading the size of a Parquet page from its header](docs/demo.gif)

## Functions

| Function                        | Kind   | What it does                                                                                     |
| ------------------------------- | ------ | ------------------------------------------------------------------------------------------------ |
| `read_exif(pattern)`            | table  | one row per file matching a path or glob: 27 columns of EXIF, XMP and C2PA data                  |
| `image_metadata(blob)`          | scalar | the same columns for image bytes already in a `BLOB`, as one `STRUCT`                            |
| `read_varint(blob, offset)`     | scalar | reads one unsigned varint (the Parquet page header encoding), or `NULL` if invalid (local build) |
| `read_parquet_image(file, ...)` | scalar | one image from a Parquet file, read by the byte range that holds it (local build)                |
| `parquet_image_locations(...)`  | table  | where each image lies in Parquet files: the arguments of `read_parquet_image` (local build)      |

## Python package: image datasets in Parquet

The folder [`python/`](python/README.md) holds a Python package for image datasets stored as
Parquet, such as those on the Hugging Face Hub. `index()` scans the files once and keeps an in-memory
index that says what each image is and where it lies. With it you can filter, remove exact duplicates
and read single images from the original files, without a second copy of the dataset. The index is
cached for the process and built again when a file changes in size or modification time.

The [example above](#example-from-parquet-files-to-image-files) shows the main path. A selection
also drops exact duplicates and feeds a PyTorch `DataLoader`:

```python
train = images.filter(split="train", min_width=256, min_height=256).drop_duplicates()
photos = duckroom.dataset(train)    # (PIL image, label) pairs
```

The benchmark in [`python/benchmark/`](python/benchmark/README.md) compares the in-memory index with
querying the original Parquet files directly with DuckDB.

`duckroom.read_exif()` reads the metadata of any folder of photos:
`duckroom.read_exif("~/Pictures/**/*")` returns a `pyarrow.Table` with one row per file, the same
columns as the SQL function. It caches the table the same way, so a second call does not read the
headers again unless a file was added, removed or changed.

`read_varint` and the helpers in `src/parquet_pages.cpp` are the
first C++ pieces of the same idea, finding an image's bytes in a Parquet file without decompressing
the rest; see [index-plan.md](docs/index-plan.md).

## Documentation

| Page                                       | Contents                                                                                     |
| ------------------------------------------ | -------------------------------------------------------------------------------------------- |
| [docs/reference.md](docs/reference.md)     | every column, NULL rules, example queries, tips for your own photos, limitations             |
| [docs/provenance.md](docs/provenance.md)   | AI labels and Content Credentials (C2PA): what is read, what is not verified                 |
| [docs/development.md](docs/development.md) | build, run a local build, tests, checks before a pull request, source layout                 |
| [python/README.md](python/README.md)       | the Python package: `read_exif()`, `audit()`, `index()`, `Selection`, `dataset()`            |
| [docs/index-plan.md](docs/index-plan.md)   | design of `index()`: how an image is read without its whole Parquet page, and the open steps |
| [docs/UPDATING.md](docs/UPDATING.md)       | moving to a new DuckDB version                                                               |

## Contributing

Bug reports and feature requests are welcome in
[GitHub issues](https://github.com/minhh-nguyen/duckroom/issues). For a pull request, start with
[development.md](docs/development.md): it covers the build, the tests and the checks to run first.

## License

MIT, as inherited from the DuckDB extension template; see [LICENSE](LICENSE).
