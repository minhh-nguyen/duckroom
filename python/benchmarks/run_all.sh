#!/bin/zsh
# Run the whole benchmark: three datasets, one after the other, then draw the reports.
# Never run two benchmarks at once: each uses every core, and they would disturb each other.
#
# From the python folder:  benchmarks/run_all.sh
# One dataset only:        benchmarks/run_all.sh cifar10-local
set -e
cd "$(dirname "$0")/.."

export DUCKROOM_EXTENSION=${DUCKROOM_EXTENSION:-../build/release/extension/duckroom/duckroom.duckdb_extension}
export PYTHONPATH=. PYTHONDONTWRITEBYTECODE=1
REPS=5

if [[ ! -f $DUCKROOM_EXTENSION ]]; then
  echo "extension not found: $DUCKROOM_EXTENSION (build it with make, or set DUCKROOM_EXTENSION)" >&2
  exit 1
fi
if pgrep -f "local_benchmark.py" >/dev/null; then
  echo "another benchmark is already running; stop it first" >&2
  exit 1
fi

bench() { uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow --with numpy \
  python benchmarks/local_benchmark.py "$@"; }

run() {  # name  files  image-column  label-column
  [[ -n $ONLY && $ONLY != "$1" ]] && return
  echo "=== $1  $(date +%T)"
  bench "$2" --image "$3" --label "$4" --layouts original,optimized,index --reps $REPS --out "benchmarks/results/$1"
  uv run --no-project --with matplotlib python benchmarks/plot_benchmark.py "benchmarks/results/$1"
}
ONLY=$1

run pet-local       "data/timm_oxford-iiit-pet/train-*.parquet"       image.bytes label
run cifar10-local   "data/uoft-cs_cifar10/train-*.parquet"            img.bytes   label
run imagenet2-local "data/ILSVRC_imagenet-1k/train-0000[01]-of-*.parquet" image.bytes label
echo "=== done  $(date +%T)"
