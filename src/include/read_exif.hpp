#pragma once

#include "duckdb.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"

namespace duckdb {

//! Builds the read_exif table function, ready to be registered in LoadInternal.
TableFunction GetReadExifFunction();
//! Builds the image_metadata(blob) scalar function: read_exif's metadata columns as one STRUCT.
ScalarFunction GetImageMetadataFunction();

} // namespace duckdb
