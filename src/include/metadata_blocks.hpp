#pragma once

// Shared by the parsers: helpers that read bytes, and the readers of the metadata blocks found
// inside image files (a TIFF block with EXIF tags, an XMP packet, a C2PA manifest).
// Internal to the extension: SQL code uses exif_parser.hpp.

#include "exif_parser.hpp"
#include "utf8proc_wrapper.hpp"

#include <cstring>

namespace duckdb {

// Reads a 2-byte number: little-endian ("II", 2A 00 = 42) or big-endian ("MM", 00 2A = 42).
// The caller must check that offset + 2 <= size.
inline uint16_t ReadU16(const uint8_t *data, idx_t offset, bool little_endian) {
	if (little_endian) {
		return static_cast<uint16_t>(data[offset] | (data[offset + 1] << 8));
	}
	return static_cast<uint16_t>((data[offset] << 8) | data[offset + 1]);
}

// Reads a 4-byte number in either byte order. The caller must check that offset + 4 <= size.
inline uint32_t ReadU32(const uint8_t *data, idx_t offset, bool little_endian) {
	uint32_t b0 = data[offset];
	uint32_t b1 = data[offset + 1];
	uint32_t b2 = data[offset + 2];
	uint32_t b3 = data[offset + 3];
	if (little_endian) {
		return b0 | (b1 << 8) | (b2 << 16) | (b3 << 24);
	}
	return (b0 << 24) | (b1 << 16) | (b2 << 8) | b3;
}

// True when `key` (a string literal, without its ending 0 byte) lies at data[pos] and fits in the data.
template <idx_t N>
inline bool HasKey(const uint8_t *data, idx_t size, idx_t pos, const char (&key)[N]) {
	return pos <= size && N - 1 <= size - pos && memcmp(data + pos, key, N - 1) == 0;
}

// Sets `out` to text[0, length) when it is valid, non-empty UTF-8, and returns whether it did.
// A damaged file can hold bytes that are not valid text; DuckDB rejects those in a VARCHAR, which
// would fail the whole query, so they count as missing instead.
inline bool SetText(const uint8_t *text, idx_t length, string &out) {
	auto chars = reinterpret_cast<const char *>(text);
	if (length == 0 || !Utf8Proc::IsValid(chars, length)) {
		return false;
	}
	out = string(chars, length);
	return true;
}

// IPTC source types are URLs such as http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia;
// sets `out` to the part after the last '/'.
inline bool SetSourceType(const uint8_t *text, idx_t length, string &out) {
	string value;
	if (!SetText(text, length, value)) {
		return false;
	}
	auto slash = value.rfind('/');
	if (slash != string::npos) {
		value.erase(0, slash + 1);
	}
	if (value.empty()) {
		return false;
	}
	out = value;
	return true;
}

// What a walk over a file collects before it fills ImageMetadata (see Finish).
struct Found {
	string xmp_source_type;
	string generator_info_name;  // from claim_generator_info
	string generator_claim_text; // from claim_generator
};

// exif_parser.cpp: combines what a walk found into `result`; returns true for the parsers.
bool Finish(ImageMetadata &result, const Found &found);

// tiff_reader.cpp: the EXIF tags of a TIFF block (camera, time, position, exposure).
void ReadTiffTags(const uint8_t *tiff, idx_t size, ImageMetadata &result);

// xmp_reader.cpp: an XMP packet (source type, title, author, keywords).
void ReadXmp(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found);

// c2pa_reader.cpp: whether a JUMBF box is a C2PA manifest store, and the fields of a piece of one.
bool IsC2paJumbf(const uint8_t *jumbf, idx_t length);
void ReadC2pa(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found);

} // namespace duckdb
