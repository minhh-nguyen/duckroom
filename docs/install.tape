# Records docs/install.gif: installing the Python package from a clean folder.
# Run from the repository root, once the package is on PyPI (the commands below are the real ones):
#   vhs docs/install.tape
# Needs vhs, ttyd, ffmpeg and uv. It makes a temporary folder and leaves the repository unchanged.
Output docs/install.gif

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 40ms
Set Theme "Catppuccin Mocha"

# The sample photo comes from the repository's test images.
Hide
Type "unset AI_AGENT; export PS1='$ '; R=$PWD; cd $(mktemp -d); cp $R/test/data/a.jpg photo.jpg; clear"
Enter
Show

Type "# 1. A virtual environment (Python 3.12 or newer)"
Enter
Type "python3 -m venv .venv && source .venv/bin/activate"
Enter
Sleep 4s

Type "# 2. The package"
Enter
Type "pip install duckroom"
Enter
Sleep 25s

Type "# 3. Its DuckDB extension, once per machine"
Enter
Type `python -c "import duckdb; duckdb.sql('INSTALL duckroom FROM community')"`
Enter
Sleep 6s

Type "# 4. Try it"
Enter
Type `python -c "import duckroom; print(duckroom.read_exif('photo.jpg').to_pylist()[0]['device'])"`
Enter
Sleep 6s
