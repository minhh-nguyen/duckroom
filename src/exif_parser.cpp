#include "exif_parser.hpp"

namespace duckdb {

// Reads a 2-byte big-endian number ("MM" byte order) starting at data[offset].
// Example: the bytes 00 2A give 42, and 01 44 give 324.
// The caller must check that offset + 2 <= size before calling.
static uint16_t ReadU16BE(const uint8_t *data, idx_t offset) {
	// TODO: combine data[offset] (high byte) and data[offset + 1] (low byte)
	return 0;
}

bool ReadExifModel(const uint8_t *data, idx_t size, string &model) {
	// TODO (D2): return false if there are fewer than 2 bytes
	if (size < 2) {
		return false;
	}
	// TODO (D2): return false if the first two bytes are not FF D8 (start of a JPEG)
	if (data[0] != 0xFF || data[1] != 0xD8) {
		return false;
	}
	// TODO (D2, temporary): set model = "JPEG" and return true, to see the check work in SQL
	model = "JPEG";
	// TODO (D3): walk the segments to find APP1 (FF E1) that starts with "Exif\0\0"
	// TODO (D4): read the TIFF header, walk IFD0, find tag 0x0110 and copy its text into model
	return true;
}

} // namespace duckdb
