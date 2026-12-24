#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace duckdb {
// Reads the varint at data[offset] and moves offset past it.
// Returns false when the number runs past size or is longer than 10 bytes.
bool ReadVarint(const uint8_t *data, size_t size, size_t &offset, uint64_t &value);
// Turns a zigzag-encoded unsigned number back into a signed one.
int64_t ZigzagDecode(uint64_t value);
// Decompresses a range of Snappy elements that has no length in front of it, such as the fragments
// of one image. raw_size is the length they must give. Returns false when they do not give it.
bool SnappyDecompressRange(const uint8_t *data, size_t size, uint8_t *raw, uint32_t raw_size);

// One value of the Thrift compact protocol, the format of parquet footers and page headers.
struct ThriftValue {
	int64_t number = 0;             // bool (1 or 0) and whole numbers
	const uint8_t *bytes = nullptr; // binary and string: points into the data that was read
	size_t length = 0;
	std::vector<int16_t> ids;       // struct: the field number of each item
	std::vector<ThriftValue> items; // struct fields, or list elements

	// Returns the field of a struct with this number, or null when it is not there.
	const ThriftValue *Field(int16_t id) const;
};

// Reads one Thrift struct at data[offset] and moves offset past it. Returns false when the data is
// damaged or ends inside the struct.
bool ReadThriftStruct(const uint8_t *data, size_t size, size_t &offset, ThriftValue &result);
// Fills starts with where each 64 KiB fragment of a Snappy block begins, and then the end of the
// block. Returns false when the block is damaged, does not hold raw_size bytes, or a fragment needs
// bytes of an earlier one, so it cannot be decompressed alone.
bool SnappyFragmentStarts(const uint8_t *block, size_t size, uint64_t raw_size, std::vector<size_t> &starts);
} // namespace duckdb
