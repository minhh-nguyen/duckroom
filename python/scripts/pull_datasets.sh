#!/bin/sh
# Pull the parquet files of Hugging Face datasets, named <split>-00000-of-0000N.parquet
# so duckroom reads the split from the file name. Usage: pull_datasets.sh owner/name...
set -eu

root=${DATA_ROOT:-data}

for repo in "$@"; do
    out="$root/$(printf '%s' "$repo" | tr '/' '_')"
    # Two steps, not a pipe: sh only sees the exit code of the last command of a pipe.
    listing=$(curl -fsS "https://datasets-server.huggingface.co/parquet?dataset=$repo") || {
        echo "error: no parquet files listed for $repo; check the name" >&2
        exit 1
    }
    files=$(printf '%s' "$listing" | python3 -c '
import collections, json, sys

splits = collections.defaultdict(list)
for f in json.load(sys.stdin)["parquet_files"]:
    splits[f["split"]].append(f["url"])
for split, urls in splits.items():
    for i, url in enumerate(urls):
        print(url, f"{split}-{i:05d}-of-{len(urls):05d}.parquet")
')
    mkdir -p "$out"
    printf '%s\n' "$files" | while read -r url file; do
        if [ -s "$out/$file" ]; then
            echo "skip $out/$file"
        else
            echo "pull $out/$file"
            # The real name only once complete, so an interrupted download is not skipped later.
            curl -fL --retry 3 -o "$out/$file.tmp" "$url"
            mv "$out/$file.tmp" "$out/$file"
        fi
    done
done
