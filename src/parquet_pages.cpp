// Reads the varint at data[offset] and moves offset past it.
// Returns false when the number runs past size or is longer than 10 bytes.
#include "parquet_pages.hpp"

namespace duckdb {

constexpr uint8_t BYTE_PART_LENGTH = 7;

// used for signed numbers
// idea: small numbers use less byte, big numbers uses more bytes
// zigzag maps signed to unsigned: 0, -1, 1, -2, 2 -> 0, 1, 2, 3, 4
// e.g., 3 (0b11) -> (3 >> 1) ^ -(3 & 1) = 1 ^ -1 = -2
// e.g., 4 (0b100) -> (4 >> 1) ^ -(4 & 1) = 2 ^ 0 = 2
int64_t ZigzagDecode(uint64_t value) {
	// -(value & 1) is all ones when value is odd (negative), else all zeros
	return static_cast<int64_t>(value >> 1) ^ -static_cast<int64_t>(value & 1);
}

// used for unsigned numbers
// moved through each byte buffer and decompress
// (0xAC & 0x7F) = 44
// (0x02 & 0x7F) << 7 = 256
// 44 + 256 = 300
// Task: decompress
//
// parser never reads when goes out of buffer
// Return false when:
// offset >= size when parser still needs to read. Buffer has been stop in the middle
// did read 10 byte but still has 1 flag -> false data
bool ReadVarint(const uint8_t *data, size_t size, size_t &offset, uint64_t &value) {
	value = 0;
	uint64_t shift = 0;
	// go over 10 byte * BYTE_PART_LENGTH -> false data
	// (uint64 has 64 bit, each byte varint has only 7 bit)
	const uint8_t BYTE_LIMIT = 10 * BYTE_PART_LENGTH;
	for (;;) {
		if (offset >= size) {
			return false;
		}
		uint64_t byte = data[offset];
		offset++;
		// bit mask
		// 0x7F = 0111 1111
		// 0x80 = 1000 0000
		value |= (byte & 0x7F) << shift;
		if (shift == 63 && (byte & 0x7E)) {
			return false;
		}
		if ((byte & 0x80) == 0) {
			return true;
		}
		shift += BYTE_PART_LENGTH;
		if (shift >= BYTE_LIMIT) {
			return false;
		}
	}
}

} // namespace duckdb
