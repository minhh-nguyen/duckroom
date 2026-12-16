#pragma once

#include "duckdb.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {
bool ReadVarint(const uint8_t *data, size_t size, size_t &offset, uint64_t &value);
}
