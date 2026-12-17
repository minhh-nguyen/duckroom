#pragma once
#include "duckdb.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {
ScalarFunction GetReadVarintFunction();
} // namespace duckdb
