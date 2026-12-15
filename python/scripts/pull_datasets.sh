#!/bin/sh
# Pull the parquet files of Hugging Face datasets, named <split>-00000-of-0000N.parquet
# so duckroom reads the split from the file name. Usage: pull_datasets.sh owner/name...
# Gated datasets (e.g. ILSVRC/imagenet-1k) need HF_TOKEN in the environment.
# SPLITS=train and SHARDS=2 fetch only the first two train shards.
set -eu

root=${DATA_ROOT:-data}
token=${HF_TOKEN:-}

# HF_TOKEN from the environment, or from the first .env file that has it:
# $ENV_FILE, ./.env, python/.env, or the repository root.
read_token() {
    sed -n \
        -e 's/^[[:space:]]*export[[:space:]]\{1,\}HF_TOKEN[[:space:]]*=[[:space:]]*//p' \
        -e 's/^[[:space:]]*HF_TOKEN[[:space:]]*=[[:space:]]*//p' "$1" |
        tr -d '\r' |
        tail -n 1 |
        sed -e 's/[[:space:]]*$//' -e "s/^[\"']//" -e "s/[\"']$//"
}

if [ -z "$token" ]; then
    here=$(dirname "$0")
    for candidate in "${ENV_FILE:-./.env}" "./.env" "$here/../.env" "$here/../../.env"; do
        if [ -f "$candidate" ]; then
            token=$(read_token "$candidate")
            if [ -n "$token" ]; then
                break
            fi
        fi
    done
fi

listing() {  # listing URL
    if [ -n "$token" ]; then
        curl -fsS -H "Authorization: Bearer $token" "$1"
    else
        curl -fsS "$1"
    fi
}

download() {  # download URL TARGET
    if [ -n "$token" ]; then
        curl -fL --retry 3 -H "Authorization: Bearer $token" -o "$2" "$1"
    else
        curl -fL --retry 3 -o "$2" "$1"
    fi
}

for repo in "$@"; do
    out="$root/$(printf '%s' "$repo" | tr '/' '_')"
    # Two steps, not a pipe: sh only sees the exit code of the last command of a pipe.
    files_listing=$(listing "https://datasets-server.huggingface.co/parquet?dataset=$repo") || {
        echo "error: no parquet files listed for $repo; check the name, accept the license, or set HF_TOKEN" >&2
        exit 1
    }
    files=$(printf '%s' "$files_listing" | python3 -c '
import collections, json, os, sys

wanted = {s for s in os.environ.get("SPLITS", "").split(",") if s}
shards = int(os.environ.get("SHARDS", "0") or "0")
splits = collections.defaultdict(list)
for f in json.load(sys.stdin)["parquet_files"]:
    splits[f["split"]].append(f["url"])
for split, urls in splits.items():
    if wanted and split not in wanted:
        continue
    chosen = urls[:shards] if shards > 0 else urls
    for i, url in enumerate(chosen):
        print(url, f"{split}-{i:05d}-of-{len(urls):05d}.parquet")
')
    if [ -z "$files" ]; then
        echo "no parquet files selected for $repo" >&2
        continue
    fi
    mkdir -p "$out"
    printf '%s\n' "$files" | while read -r url file; do
        if [ -s "$out/$file" ]; then
            echo "skip $out/$file"
        else
            echo "pull $out/$file"
            # The real name only once complete, so an interrupted download is not skipped later.
            download "$url" "$out/$file.tmp"
            mv "$out/$file.tmp" "$out/$file"
        fi
    done
done
