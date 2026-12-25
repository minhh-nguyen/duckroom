# Records docs/demo.mp4. Run from the repository root, after `make`:
#   vhs docs/demo.tape
# Uses the community build of the extension, so it shows what `INSTALL` gives a user. Needs the
# DuckDB v2.0.1 shell as `duckdb` on PATH. Writes /tmp/duckroom-demo.parquet.
Output docs/demo.mp4

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 10ms
Set Theme "Catppuccin Mocha"

# DuckDB switches to a plain "agent" output when AI_AGENT is set; the demo wants the normal shell.
Hide
Type "unset AI_AGENT; export PS1='$ '; rm -f /tmp/duckroom-demo.parquet; clear"
Enter
Show

Type "duckdb"
Enter
Sleep 500ms
Type "INSTALL duckroom FROM community;"
Enter
Sleep 2s
Type "LOAD duckroom;"
Enter
Sleep 1s

# Ctrl+L clears the DuckDB shell screen between scenes
Ctrl+L
Type "-- 1. read_exif: one row per file in a folder (globs: *, **, ~)"
Enter
Type "SELECT filename, size, format, width, height FROM read_exif('test/data/*')"
Enter
Type "WHERE format IS NOT NULL ORDER BY 1;"
Enter
Sleep 3500ms

Ctrl+L
Type "-- 2. Which camera, which lens, when?"
Enter
Type "SELECT filename, device, lens, taken_at, iso FROM read_exif('test/data/**/*')"
Enter
Type "WHERE device IS NOT NULL ORDER BY 1;"
Enter
Sleep 4s

Ctrl+L
Type "-- 3. Which files declare AI, or carry Content Credentials (C2PA)?"
Enter
Type "SELECT filename, has_c2pa, source_type, generator FROM read_exif('test/data/**/*')"
Enter
Type "WHERE has_c2pa OR source_type IS NOT NULL ORDER BY 1;"
Enter
Sleep 4s

Ctrl+L
Type "-- 4. Images stored in a Parquet file: image_metadata(blob) reads them in place"
Enter
Type "CREATE TABLE photos AS SELECT filename, content FROM read_blob('test/data/*.jp*g');"
Enter
Type "COPY photos TO '/tmp/duckroom-demo.parquet' (FORMAT parquet, COMPRESSION snappy);"
Enter
Sleep 500ms
Type "SELECT image_metadata(content).device AS device, count(*) AS images"
Enter
Type "FROM read_parquet('/tmp/duckroom-demo.parquet') GROUP BY 1 ORDER BY 2 DESC, 1;"
Enter
Sleep 4s
