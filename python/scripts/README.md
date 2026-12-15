# Scripts

## `pull_datasets.sh`: download datasets to test with

Downloads the parquet files of one or more public Hugging Face datasets. It needs `curl` and
`python3`, and no account.

Run it from the `python/` folder, with one or more `owner/name`:

```sh
sh scripts/pull_datasets.sh AI-Lab-Makerere/beans
sh scripts/pull_datasets.sh AI-Lab-Makerere/beans microsoft/cats_vs_dogs
```

Beans is about 180 MB, cats_vs_dogs about 720 MB.

### Where the files go

Each dataset gets its own folder in `data/`, which git ignores. The `/` in the name becomes `_`:

```text
data/
├── AI-Lab-Makerere_beans/
│   ├── test-00000-of-00001.parquet
│   ├── train-00000-of-00001.parquet
│   └── validation-00000-of-00001.parquet
└── microsoft_cats_vs_dogs/
    ├── train-00000-of-00002.parquet
    └── train-00001-of-00002.parquet
```

The path is relative to the folder you run the script from. Set `DATA_ROOT` to use another one:

```sh
DATA_ROOT=~/datasets sh scripts/pull_datasets.sh AI-Lab-Makerere/beans
```

### Use the files

duckroom reads the split from the file name, so the folder works as it is:

```python
import duckroom

data = "data/AI-Lab-Makerere_beans"
print(duckroom.audit(data))
duckroom.optimize(data, split="train", out="data/beans-optimized")
```

### Good to know

- **Running it again** downloads only the files that are missing (`skip` or `pull` on each line). It
  does not check for a newer version: delete the folder to get one.
- **After an interrupted download**, run it again. An incomplete file is named `.tmp`, so it is
  downloaded again from the start.
- **`no parquet files listed`** means that the name is wrong, or that the dataset is private or gated:
  the script sends no token. It stops there with exit code 1.
- **Datasets with several configurations** end up mixed: files of the same split are numbered
  together, whatever their configuration.
- The files are the parquet version that Hugging Face makes of each dataset. For a very large dataset
  it can hold only a part of the rows.
