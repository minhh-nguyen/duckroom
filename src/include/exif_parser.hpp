#pragma once

#include "duckdb.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {

// Detects the image format from the first bytes of a file (its "magic bytes").
// Returns "jpeg" or "png", or an empty string when the format is unknown.
string DetectFormat(const uint8_t *data, idx_t size);

// Looks for the EXIF Model tag (the camera model) in the first bytes of a JPEG file.
// Returns true and sets `model` when found; returns false for non-JPEG data or missing EXIF.
bool ReadExifModel(const uint8_t *data, idx_t size, string &model);

} // namespace duckdb
