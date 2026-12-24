#define DUCKDB_EXTENSION_MAIN

#include "duckroom_extension.hpp"
#include "duckdb.hpp"
#include "duckdb/parser/parsed_data/create_scalar_function_info.hpp"
#include "duckdb/parser/parsed_data/create_table_function_info.hpp"
#include "read_exif.hpp"
#include "read_parquet_image.hpp"
#include "read_varint.hpp"

namespace duckdb {

// Descriptions and examples show up in duckdb_functions() and on the generated extension docs page.
static FunctionDescription Describe(vector<string> parameter_names, vector<LogicalType> parameter_types,
                                    const string &description, const string &example) {
	FunctionDescription result;
	result.parameter_names = std::move(parameter_names);
	result.parameter_types = std::move(parameter_types);
	result.description = description;
	result.examples = {example};
	return result;
}

static void LoadInternal(ExtensionLoader &loader) {
	CreateTableFunctionInfo read_exif(GetReadExifFunction());
	read_exif.descriptions.push_back(
	    Describe({"pattern"}, {LogicalType::VARCHAR},
	             "Reads the metadata (EXIF, XMP, C2PA) of every JPEG, PNG or HEIC file matching a path or glob "
	             "pattern, one row per file.",
	             "SELECT filename, device, taken_at FROM read_exif('~/Pictures/**/*') WHERE format = 'jpeg'"));
	loader.RegisterFunction(std::move(read_exif));

	CreateScalarFunctionInfo image_metadata(GetImageMetadataFunction());
	image_metadata.descriptions.push_back(
	    Describe({"image"}, {LogicalType::BLOB},
	             "Returns the metadata of a JPEG, PNG or HEIC image stored as a BLOB, as a STRUCT with the columns of "
	             "read_exif.",
	             "SELECT image_metadata(content).device FROM read_blob('photo.jpg')"));
	loader.RegisterFunction(std::move(image_metadata));

	CreateScalarFunctionInfo read_varint(GetReadVarintFunction());
	read_varint.descriptions.push_back(
	    Describe({"data", "offset"}, {LogicalType::BLOB, LogicalType::BIGINT},
	             "Reads one unsigned varint (LEB128) from a BLOB, starting at a 0-based byte offset; NULL for an "
	             "out-of-range offset or invalid varint.",
	             "SELECT read_varint('\\xAC\\x02'::BLOB, 0)"));
	loader.RegisterFunction(std::move(read_varint));

	CreateScalarFunctionInfo read_parquet_image(GetReadParquetImageFunction());
	read_parquet_image.descriptions.push_back(
	    Describe({"file", "codec", "read_offset", "read_length", "raw_length", "skip", "size"},
	             {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::BIGINT, LogicalType::BIGINT,
	              LogicalType::BIGINT, LogicalType::BIGINT, LogicalType::BIGINT},
	             "Reads one image from a parquet file by the byte range that holds it, without the rest of its page; "
	             "codec is the parquet compression of the column.",
	             "SELECT read_parquet_image('train.parquet', 'SNAPPY', 4096, 70000, 65536, 120, 5000)"));
	loader.RegisterFunction(std::move(read_parquet_image));

	CreateTableFunctionInfo image_locations(GetParquetImageLocationsFunction());
	image_locations.descriptions.push_back(
	    Describe({"pattern", "column"}, {LogicalType::VARCHAR, LogicalType::VARCHAR},
	             "Lists where each image of a BLOB column lies in the parquet files matching a path or glob, as the "
	             "arguments of read_parquet_image.",
	             "SELECT * FROM parquet_image_locations('data/*.parquet', 'image.bytes')"));
	loader.RegisterFunction(std::move(image_locations));
}

void DuckroomExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string DuckroomExtension::Name() {
	return "duckroom";
}

std::string DuckroomExtension::Version() const {
#ifdef EXT_VERSION_DUCKROOM
	return EXT_VERSION_DUCKROOM;
#else
	return "";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(duckroom, loader) {
	duckdb::LoadInternal(loader);
}
}
