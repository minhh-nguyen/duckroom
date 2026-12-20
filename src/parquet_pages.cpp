#include "parquet_pages.hpp"
#include "snappy.h"
#include <vector>

namespace duckdb {

constexpr uint8_t BYTE_PART_LENGTH = 7;

/// used for signed numbers
/// idea: small numbers use less byte, big numbers uses more bytes
/// zigzag maps signed to unsigned: 0, -1, 1, -2, 2 -> 0, 1, 2, 3, 4
/// e.g., 3 (0b11) -> (3 >> 1) ^ -(3 & 1) = 1 ^ -1 = -2
/// e.g., 4 (0b100) -> (4 >> 1) ^ -(4 & 1) = 2 ^ 0 = 2
int64_t ZigzagDecode(uint64_t value) {
	// -(value & 1) is all ones when value is odd (negative), else all zeros
	return static_cast<int64_t>(value >> 1) ^ -static_cast<int64_t>(value & 1);
}

/// moved through each byte buffer and decompress
/// (0xAC & 0x7F) = 44
/// (0x02 & 0x7F) << 7 = 256
/// 44 + 256 = 300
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

bool SnappyDecompressRange(const uint8_t *data, size_t size, uint8_t *raw, uint32_t raw_size) {
	// A Snappy block starts with its raw length as a varint; the range in the file does not.
	std::vector<char> block;
	block.reserve(size + 5);
	uint32_t length = raw_size;
	while (length >= 0x80) {
		block.push_back(static_cast<char>((length & 0x7F) | 0x80));
		length >>= BYTE_PART_LENGTH;
	}
	block.push_back(static_cast<char>(length));
	block.insert(block.end(), reinterpret_cast<const char *>(data), reinterpret_cast<const char *>(data) + size);

	// Checks every element against both buffers, and that they give exactly raw_size bytes.
	// An empty vector may have no buffer, and Snappy must not get a null pointer.
	char nothing = 0;
	return duckdb_snappy::RawUncompress(block.data(), block.size(),
	                                    raw_size ? reinterpret_cast<char *>(raw) : &nothing);
}

} // namespace duckdb
