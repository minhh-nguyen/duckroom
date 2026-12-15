# duckroom for Python

Report what is in a local parquet image dataset, and rewrite it so that single images are cheap to
read, without decoding any image. This is an early version: only `audit()` and `optimize()` exist,
and it is not on PyPI yet.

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

## Setup

duckroom needs DuckDB v2.0.1 and the extension, installed once:

```sql
INSTALL duckroom FROM community;
```

## Tests

From this folder, after building the extension (`make` in the repository root):

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pytest --with pyarrow \
  python -m pytest tests -q
```

Only the tests of `optimize()`:

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pytest --with pyarrow \
  python -m pytest tests/test_optimize.py -x -q
```
