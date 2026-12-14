# Records docs/demo.gif. Run from the repository root:
#   vhs docs/demo.tape
# Needs DuckDB v2.0.1 on PATH (the version the community build targets) and
# network access the first time, to INSTALL duckroom FROM community.
Output docs/demo.gif

Set Shell "bash"
Set FontSize 16
Set Width 1400
Set Height 720
Set Padding 20
Set TypingSpeed 10ms
Set Theme "Catppuccin Mocha"

# DuckDB switches to a plain "agent" output when AI_AGENT is set; the demo wants the normal shell.
Hide
Type "unset AI_AGENT; export PS1='$ '; clear"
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
Sleep 500ms

# Ctrl+L clears the DuckDB shell screen between scenes
Type "-- One row per image: size, format, pixels, orientation (globs: *, **, ~)"
Enter
Type "SELECT filename, size, format, width, height, orientation FROM read_exif('test/data/*') ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Camera, lens and software"
Enter
Type "SELECT filename, brand, device, software, left(lens, 36) AS lens"
Enter
Type "FROM read_exif('test/data/**/*') WHERE device IS NOT NULL"
Enter
Type "ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Capture settings"
Enter
Type "SELECT filename, iso, f_number, round(exposure_time, 4) AS exposure_s,"
Enter
Type "       focal_length, focal_length_35mm, flash"
Enter
Type "FROM read_exif('test/data/**/*') WHERE iso IS NOT NULL"
Enter
Type "ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Time, time zone and place"
Enter
Type "SELECT filename, taken_at, taken_at_utc,"
Enter
Type "       round(latitude, 4) AS latitude, round(longitude, 4) AS longitude,"
Enter
Type "       altitude"
Enter
Type "FROM read_exif('test/data/**/*')"
Enter
Type "WHERE taken_at_utc IS NOT NULL OR latitude IS NOT NULL"
Enter
Type "ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- XMP: title, author and keywords"
Enter
Type "SELECT filename, title, author, keywords"
Enter
Type "FROM read_exif('test/data/**/*') WHERE title IS NOT NULL ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Content Credentials (C2PA) and AI source labels"
Enter
Type "SELECT filename, has_c2pa, source_type, generator"
Enter
Type "FROM read_exif('test/data/**/*')"
Enter
Type "WHERE has_c2pa OR source_type IS NOT NULL"
Enter
Type "ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Which files declare they were made with AI?"
Enter
Type "SELECT filename FROM read_exif('test/data/**/*')"
Enter
Type "WHERE source_type ILIKE '%trainedAlgorithmicMedia' ORDER BY 1;"
Enter
Sleep 3s

Ctrl+L
Type "-- Images already stored as BLOBs: image_metadata(blob)"
Enter
Type "CREATE TABLE images AS SELECT filename, content FROM read_blob('test/data/*.jpg');"
Enter
Sleep 500ms
Type "SELECT filename, image_metadata(content).device AS device,"
Enter
Type "       image_metadata(content).taken_at AS taken_at"
Enter
Type "FROM images ORDER BY 1;"
Enter
Sleep 4s
