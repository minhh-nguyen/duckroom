#pragma once

#include <cstddef>
#include <cstdint>

namespace duckdb {
// Reads the varint at data[offset] and moves offset past it.
// Returns false when the number runs past size or is longer than 10 bytes.
bool ReadVarint(const uint8_t *data, size_t size, size_t &offset, uint64_t &value);
// Turns a zigzag-encoded unsigned number back into a signed one.
int64_t ZigzagDecode(uint64_t value);
} // namespace duckdb
