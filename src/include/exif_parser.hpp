#pragma once

#include "duckdb.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {

// Detects the image format from the first bytes of a file (its "magic bytes").
// Returns "jpeg" or "png", or an empty string when the format is unknown.
string DetectFormat(const uint8_t *data, idx_t size);

// What one pass over the segments of a JPEG file can tell. Text fields are empty when not found.
struct JpegMetadata {
	//! EXIF Model (0x0110): the camera model, e.g. "iPhone 11"
	string model;
	//! EXIF Software (0x0131): the program that wrote the file, e.g. "Adobe Photoshop 24.1"
	string software;
	//! true when the file carries a C2PA manifest store (Content Credentials) in APP11 segments
	bool has_c2pa = false;
	//! IPTC digital source type, e.g. "trainedAlgorithmicMedia" for AI-generated images. Taken from
	//! the C2PA manifest, else from XMP. Read as written in the file: the C2PA signature is not checked.
	string source_type;
	//! The tool that wrote the C2PA manifest, e.g. "Google C2PA Core Generator Library": the first
	//! name in claim_generator_info, else the claim_generator text. Not checked against the signature.
	string generator;
	//! When a metadata segment runs past the end of the data, the number of bytes from the start of
	//! the file needed to read it whole; 0 when every segment before the image data was complete.
	idx_t bytes_needed = 0;
};

// Reads the metadata segments at the start of a JPEG file. Returns false when `data` is not a
// JPEG. Never reads outside data[0, size), so damaged files are safe.
bool ReadJpegMetadata(const uint8_t *data, idx_t size, JpegMetadata &result);

} // namespace duckdb
