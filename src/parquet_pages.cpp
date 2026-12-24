#include "parquet_pages.hpp"
#include "snappy.h"

namespace duckdb {

constexpr uint8_t BYTE_PART_LENGTH = 7;
// The C++ Snappy library compresses every block of this many raw bytes on its own.
constexpr uint64_t SNAPPY_FRAGMENT = 65536;
// Real parquet metadata nests a few levels; a damaged file must not overflow the stack.
constexpr int MAX_THRIFT_DEPTH = 32;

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

// Type numbers of the Thrift compact protocol.
enum ThriftType : uint8_t {
	THRIFT_TRUE = 1,
	THRIFT_FALSE = 2,
	THRIFT_BYTE = 3,
	THRIFT_I16 = 4,
	THRIFT_I32 = 5,
	THRIFT_I64 = 6,
	THRIFT_DOUBLE = 7,
	THRIFT_BINARY = 8,
	THRIFT_LIST = 9,
	THRIFT_SET = 10,
	THRIFT_MAP = 11,
	THRIFT_STRUCT = 12,
	THRIFT_UUID = 13
};

static bool ReadThriftValue(const uint8_t *data, size_t size, size_t &offset, uint8_t type, int depth,
                            ThriftValue &result);

static bool ReadThriftFields(const uint8_t *data, size_t size, size_t &offset, int depth, ThriftValue &result) {
	int16_t id = 0;
	for (;;) {
		if (offset >= size) {
			return false;
		}
		uint8_t header = data[offset++];
		if (header == 0) {
			return true;
		}
		uint8_t type = header & 15;
		uint8_t delta = header >> 4;
		if (delta) {
			id = static_cast<int16_t>(id + delta);
		} else {
			uint64_t raw;
			if (!ReadVarint(data, size, offset, raw)) {
				return false;
			}
			id = static_cast<int16_t>(ZigzagDecode(raw));
		}
		ThriftValue value;
		if (type == THRIFT_TRUE || type == THRIFT_FALSE) {
			value.number = type == THRIFT_TRUE; // a bool field has its value in its type
		} else if (!ReadThriftValue(data, size, offset, type, depth, value)) {
			return false;
		}
		result.ids.push_back(id);
		result.items.push_back(std::move(value));
	}
}

static bool ReadThriftValue(const uint8_t *data, size_t size, size_t &offset, uint8_t type, int depth,
                            ThriftValue &result) {
	if (depth > MAX_THRIFT_DEPTH) {
		return false;
	}
	uint64_t raw;
	switch (type) {
	case THRIFT_TRUE: // inside a list or map a bool is one byte
	case THRIFT_FALSE:
	case THRIFT_BYTE:
		if (offset >= size) {
			return false;
		}
		result.number = data[offset++] == THRIFT_TRUE;
		return true;
	case THRIFT_I16:
	case THRIFT_I32:
	case THRIFT_I64:
		if (!ReadVarint(data, size, offset, raw)) {
			return false;
		}
		result.number = ZigzagDecode(raw);
		return true;
	case THRIFT_DOUBLE:
	case THRIFT_UUID: {
		size_t width = type == THRIFT_DOUBLE ? 8 : 16; // not used here, only skipped
		if (width > size - offset) {
			return false;
		}
		offset += width;
		return true;
	}
	case THRIFT_BINARY:
		if (!ReadVarint(data, size, offset, raw) || raw > size - offset) {
			return false;
		}
		result.bytes = data + offset;
		result.length = raw;
		offset += raw;
		return true;
	case THRIFT_LIST:
	case THRIFT_SET: {
		if (offset >= size) {
			return false;
		}
		uint8_t header = data[offset++];
		uint64_t count = header >> 4;
		if (count == 15 && !ReadVarint(data, size, offset, count)) {
			return false;
		}
		// Every element takes at least one byte
		if (count > size - offset) {
			return false;
		}
		for (uint64_t i = 0; i < count; i++) {
			ThriftValue item;
			if (!ReadThriftValue(data, size, offset, header & 15, depth + 1, item)) {
				return false;
			}
			result.items.push_back(std::move(item));
		}
		return true;
	}
	case THRIFT_MAP: {
		uint64_t count;
		if (!ReadVarint(data, size, offset, count) || count > size - offset) {
			return false;
		}
		if (count == 0) {
			return true;
		}
		if (offset >= size) {
			return false;
		}
		uint8_t types = data[offset++];
		for (uint64_t i = 0; i < count; i++) {
			ThriftValue key, value; // no map is used here, only skipped
			if (!ReadThriftValue(data, size, offset, types >> 4, depth + 1, key) ||
			    !ReadThriftValue(data, size, offset, types & 15, depth + 1, value)) {
				return false;
			}
		}
		return true;
	}
	case THRIFT_STRUCT:
		return ReadThriftFields(data, size, offset, depth + 1, result);
	default:
		return false;
	}
}

const ThriftValue *ThriftValue::Field(int16_t id) const {
	for (size_t i = 0; i < ids.size(); i++) {
		if (ids[i] == id) {
			return &items[i];
		}
	}
	return nullptr;
}

bool ReadThriftStruct(const uint8_t *data, size_t size, size_t &offset, ThriftValue &result) {
	result = ThriftValue();
	return offset <= size && ReadThriftFields(data, size, offset, 0, result);
}

bool SnappyFragmentStarts(const uint8_t *block, size_t size, uint64_t raw_size, std::vector<size_t> &starts) {
	size_t at = 0;
	uint64_t total;
	if (!ReadVarint(block, size, at, total) || total != raw_size) {
		return false;
	}
	starts.assign(1, at);
	uint64_t raw = 0;
	// Reads `width` little-endian bytes at `at`
	auto read_number = [&](size_t width, uint64_t &number) {
		if (width > size - at) {
			return false;
		}
		number = 0;
		for (size_t i = 0; i < width; i++) {
			number |= static_cast<uint64_t>(block[at + i]) << (8 * i);
		}
		at += width;
		return true;
	};
	while (at < size) {
		uint8_t tag = block[at++];
		uint8_t kind = tag & 3;
		uint64_t length;
		if (kind == 0) { // literal bytes
			length = tag >> 2;
			if (length >= 60 && !read_number(length - 59, length)) {
				return false;
			}
			length++;
			if (length > size - at) {
				return false;
			}
			at += length;
		} else { // a copy of bytes that came before
			uint64_t offset;
			if (!read_number(kind == 1 ? 1 : (kind == 2 ? 2 : 4), offset)) {
				return false;
			}
			if (kind == 1) {
				length = ((tag >> 2) & 7) + 4;
				offset |= static_cast<uint64_t>(tag >> 5) << 8;
			} else {
				length = (tag >> 2) + 1;
			}
			if (offset > raw % SNAPPY_FRAGMENT) {
				return false;
			}
		}
		uint64_t fragment = raw / SNAPPY_FRAGMENT;
		raw += length;
		if (raw / SNAPPY_FRAGMENT != fragment) {
			// An element must end exactly where its fragment does
			if (raw % SNAPPY_FRAGMENT != 0) {
				return false;
			}
			starts.push_back(at);
		}
	}
	if (raw != raw_size) {
		return false;
	}
	if (starts.back() != at) { // the last fragment is shorter than the others
		starts.push_back(at);
	}
	return true;
}

} // namespace duckdb
