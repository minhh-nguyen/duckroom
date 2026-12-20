#pragma once

#include <cstddef>
#include <cstdint>

namespace duckdb {
// Reads the varint at data[offset] and moves offset past it.
// Returns false when the number runs past size or is longer than 10 bytes.
bool ReadVarint(const uint8_t *data, size_t size, size_t &offset, uint64_t &value);
// Turns a zigzag-encoded unsigned number back into a signed one.
int64_t ZigzagDecode(uint64_t value);
// Decompresses a range of Snappy elements that has no length in front of it, such as the fragments
// of one image. raw_size is the length they must give. Returns false when they do not give it.
bool SnappyDecompressRange(const uint8_t *data, size_t size, uint8_t *raw, uint32_t raw_size);
} // namespace duckdb
