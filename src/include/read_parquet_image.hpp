#pragma once

#include "duckdb.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {
// read_parquet_image(file, codec, read_offset, read_length, raw_length, skip, size) -> BLOB
ScalarFunction GetReadParquetImageFunction();
// parquet_image_locations(pattern, column): the arguments of read_parquet_image for every image
TableFunction GetParquetImageLocationsFunction();
} // namespace duckdb
