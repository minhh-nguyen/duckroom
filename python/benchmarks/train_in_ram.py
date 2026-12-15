"""Train-loop benchmark for a dataset that fits in RAM: does duckroom slow anyone down?

The files are in the page cache, and a whole epoch is read. "ram" (every image in a Python list)
is the best possible reader here. From the python folder:

    PYTHONPATH=. uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow \\
      --with numpy --with torch --with datasets --with psutil \\
      python benchmarks/train_in_ram.py "data/timm_oxford-iiit-pet/train-*.parquet" \\
      --out benchmarks/results/pet-train-in-ram

Set DUCKROOM_EXTENSION to the local build. train_common.py describes the readers.
"""

import glob
import os
from typing import cast

import psutil  # pyright: ignore[reportMissingModuleSource]

from benchmarks.train_common import parse_args, run, total_bytes

READERS = ("ram", "hf", "duckroom", "seek")


def main() -> None:
    args = parse_args(__doc__, READERS, sample=0)
    size = total_bytes(glob.glob(os.path.expanduser(cast(str, args.files))))
    if size > psutil.virtual_memory().total / 2:  # pyright: ignore[reportAny]
        raise SystemExit(
            "dataset is larger than half of the RAM; this benchmark is in-RAM only"
        )
    run(args, READERS, cold=False)


if __name__ == "__main__":
    main()
