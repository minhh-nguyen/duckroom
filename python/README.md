# duckroom for Python

Report what is in a local parquet image dataset, without decoding any image. This is an early
version: only `audit()` exists, and it is not on PyPI yet.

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

## Setup

duckroom needs DuckDB v2.0.1 and the extension, installed once:

```sql
INSTALL duckroom FROM community;
```

## Tests

From this folder, after building the extension (`make` in the repository root):

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pytest \
  python -m pytest tests -q
```

Test `audit()`

```sh
DUCKROOM_EXTENSION=../build/release/extension/duckroom/duckroom.duckdb_extension \
  uv run --no-project --with duckdb==2.0.1 --with pytest --with pyarrow \
  python -m pytest tests/test_optimize.py -x -q
```
