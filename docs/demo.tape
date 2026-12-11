# Records docs/demo.gif. Run from the repository root after building:
#   vhs docs/demo.tape
Output docs/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 12ms
Set Theme "Catppuccin Mocha"

# DuckDB switches to a plain "agent" output when AI_AGENT is set; the demo wants the normal shell.
Hide
Type "unset AI_AGENT; export PS1='$ '; clear"
Enter
Show

Type "./build/release/duckdb -unsigned"
Enter
Sleep 500ms
Type "LOAD 'build/release/extension/duckroom/duckroom.duckdb_extension';"
Enter
Sleep 500ms

# Ctrl+L clears the DuckDB shell screen between scenes
Type "-- Camera, time and size"
Enter
Type "SELECT filename, brand, device, taken_at, width, height, format FROM read_exif('test/data/*') WHERE format IS NOT NULL ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Camera settings"
Enter
Type "SELECT filename, iso, f_number, '1/' || round(1 / exposure_time)::INT AS shutter, focal_length, flash, orientation FROM read_exif('test/data/**/*') WHERE iso IS NOT NULL ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Where, and when in UTC"
Enter
Type "SELECT filename, taken_at, taken_at_utc, round(latitude, 4) AS lat, round(longitude, 4) AS lon, altitude FROM read_exif('test/data/**/*') WHERE latitude IS NOT NULL OR taken_at_utc IS NOT NULL ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Title, author and keywords from XMP"
Enter
Type "SELECT filename, title, author, keywords FROM read_exif('test/data/**/*') WHERE title IS NOT NULL ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Which images say they were made with AI?"
Enter
Type "SELECT filename, has_c2pa, source_type, generator FROM read_exif('test/data/**/*') WHERE source_type ILIKE '%trainedAlgorithmicMedia' ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Images stored inside DuckDB as BLOBs"
Enter
Type "CREATE TABLE images AS SELECT filename, content FROM read_blob('test/data/*.jpg');"
Enter
Type "SELECT filename, image_metadata(content).device AS device, image_metadata(content).lens AS lens FROM images ORDER BY 1;"
Enter
Sleep 4s
