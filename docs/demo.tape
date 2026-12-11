# Records docs/demo.gif. Run from the repository root after building:
#   vhs docs/demo.tape
Output docs/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 35ms
Set Theme "Catppuccin Mocha"

# DuckDB switches to a plain "agent" output when AI_AGENT is set; the demo wants the normal shell.
Hide
Type "unset AI_AGENT; export PS1='$ '; clear"
Enter
Show

Type "./build/release/duckdb -unsigned"
Enter
Sleep 1s

Type "LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension';"
Enter
Sleep 1s

Type "SELECT filename, brand, device, taken_at, width, height, format FROM read_exif('test/data/*') WHERE format IS NOT NULL ORDER BY filename;"
Enter
Sleep 4s

# Ctrl+L clears the DuckDB shell screen between scenes
Ctrl+L
Type "-- Where were they taken? (GPS, south and west negative)"
Enter
Type "SELECT filename, round(latitude, 4) AS latitude, round(longitude, 4) AS longitude FROM read_exif('test/data/**/*') WHERE latitude IS NOT NULL ORDER BY filename;"
Enter
Sleep 4s

Ctrl+L
Type "-- Which images say they were made with AI?"
Enter
Type "SELECT filename, has_c2pa, source_type, generator FROM read_exif('test/data/**/*') WHERE source_type ILIKE '%trainedAlgorithmicMedia' ORDER BY filename;"
Enter
Sleep 5s

Ctrl+L
Type "-- Images stored inside DuckDB as BLOBs: image_metadata reads the same fields"
Enter
Type "CREATE TABLE images AS SELECT filename, content FROM read_blob('test/data/*.jpg');"
Enter
Sleep 1s
Type "SELECT filename, image_metadata(content).device AS device, image_metadata(content).taken_at AS taken_at FROM images ORDER BY filename;"
Enter
Sleep 6s
