#pragma once

#include "duckdb.hpp"
#include "duckdb/function/scalar_function.hpp"

namespace duckdb {
// read_parquet_image(file, codec, read_offset, read_length, raw_length, skip, size) -> BLOB
ScalarFunction GetReadParquetImageFunction();
} // namespace duckdb
