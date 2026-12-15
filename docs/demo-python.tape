# Records docs/demo-python.gif. Run from the repository root, after `make`:
#   vhs docs/demo-python.tape
# Needs the Oxford-IIIT Pet parquet files in python/data/timm_oxford-iiit-pet (not in the
# repository), and uv. The local build of the extension is used, so nothing is installed.
Output docs/demo-python.gif

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 10ms
Set Theme "Catppuccin Mocha"

Hide
Type "unset AI_AGENT; export PS1='$ '; cd python; export PYTHON_BASIC_REPL=1 PYTHONPATH=$PWD DUCKROOM_EXTENSION=$PWD/../build/release/extension/duckroom/duckroom.duckdb_extension"
Enter
# The index is written in a scratch folder, and pet/data is the dataset (both splits).
Type "D=$(mktemp -d); mkdir $D/pet; ln -s $PWD/data/timm_oxford-iiit-pet $D/pet/data; cd $D; clear"
Enter
Type "uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow python -q -c 'import duckroom' && clear"
Enter
Sleep 8s
Type "uv run --no-project --with duckdb==2.0.1 --with pyarrow --with pillow python -q"
Enter
Sleep 3s
Show

Type "import duckroom"
Enter
Sleep 3s
Type "# Once: one small file with one row per image. The original files are only read."
Enter
Type 'duckroom.index("pet/data", out="pet.index.parquet")'
Enter
Sleep 5s
Type 'images = duckroom.open("pet.index.parquet")'
Enter
Sleep 2s
Type "images"
Enter
Sleep 1s

Type "# Choose images without reading any image bytes"
Enter
Type 'train = images.filter(split="train", min_width=256, min_height=256).drop_duplicates()'
Enter
Sleep 4s
Type "len(train), train.labels[:5]"
Enter
Sleep 2s

Type "# By class name, or with SQL on the index columns"
Enter
Type 'len(images.filter(label="basset_hound")), len(images.where("width > 2 * height"))'
Enter
Sleep 3s

Type "# 100 random images, the same ones for the same seed"
Enter
Type "chosen = train.sample(100, seed=0)"
Enter
Sleep 2s
Type "chosen"
Enter
Sleep 2s

Type "# Read single images, or several in one call, from the original files"
Enter
Type "len(train[0]), [len(b) for b in chosen.fetch([0, 5, 9])]"
Enter
Sleep 3s

Type "# A PyTorch-style dataset: (PIL image, label)"
Enter
Type "photos = duckroom.dataset(train)"
Enter
Sleep 3s
Type "image, label = photos[0]"
Enter
Sleep 3s
Type "image.size, image.mode, label"
Enter
Sleep 4s
