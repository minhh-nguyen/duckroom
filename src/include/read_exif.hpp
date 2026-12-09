#pragma once

#include "duckdb.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {

//! Builds the read_exif table function, ready to be registered in LoadInternal.
TableFunction GetReadExifFunction();

} // namespace duckdb
