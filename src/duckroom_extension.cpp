#include "read_varint.hpp"
#define DUCKDB_EXTENSION_MAIN

#include "duckroom_extension.hpp"
#include "duckdb.hpp"
#include "duckdb/parser/parsed_data/create_scalar_function_info.hpp"
#include "duckdb/parser/parsed_data/create_table_function_info.hpp"
#include "read_exif.hpp"
#include "read_parquet_image.hpp"

namespace duckdb {

// Descriptions and examples show up in duckdb_functions() and on the generated extension docs page.
static FunctionDescription Describe(const string &parameter, const LogicalType &type, const string &description,
                                    const string &example) {
	FunctionDescription result;
	result.parameter_names = {parameter};
	result.parameter_types = {type};
	result.description = description;
	result.examples = {example};
	return result;
}

static void LoadInternal(ExtensionLoader &loader) {
	CreateTableFunctionInfo read_exif(GetReadExifFunction());
	read_exif.descriptions.push_back(
	    Describe("pattern", LogicalType::VARCHAR,
	             "Reads the metadata (EXIF, XMP, C2PA) of every JPEG or PNG file matching a path or glob pattern, one "
	             "row per file.",
	             "SELECT filename, device, taken_at FROM read_exif('~/Pictures/**/*') WHERE format = 'jpeg'"));
	loader.RegisterFunction(std::move(read_exif));

	CreateScalarFunctionInfo image_metadata(GetImageMetadataFunction());
	image_metadata.descriptions.push_back(Describe(
	    "image", LogicalType::BLOB,
	    "Returns the metadata of a JPEG or PNG image stored as a BLOB, as a STRUCT with the columns of read_exif.",
	    "SELECT image_metadata(content).device FROM read_blob('photo.jpg')"));
	loader.RegisterFunction(std::move(image_metadata));

	CreateScalarFunctionInfo read_varint(GetReadVarintFunction());
	FunctionDescription varint_description;
	varint_description.parameter_names = {"data", "offset"};
	varint_description.parameter_types = {LogicalType::BLOB, LogicalType::BIGINT};
	varint_description.description =
	    "Reads one unsigned varint (LEB128) from a BLOB, starting at a 0-based byte offset; NULL for an "
	    "out-of-range offset or invalid varint.";
	varint_description.examples = {"SELECT read_varint('\\xAC\\x02'::BLOB, 0)"};
	read_varint.descriptions.push_back(std::move(varint_description));
	loader.RegisterFunction(std::move(read_varint));

	CreateScalarFunctionInfo read_parquet_image(GetReadParquetImageFunction());
	FunctionDescription image_description;
	image_description.parameter_names = {"file", "codec", "read_offset", "read_length", "raw_length", "skip", "size"};
	image_description.parameter_types = {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::BIGINT,
	                                     LogicalType::BIGINT,  LogicalType::BIGINT,  LogicalType::BIGINT,
	                                     LogicalType::BIGINT};
	image_description.description =
	    "Reads one image from a parquet file by the byte range that holds it, without the rest of its page; "
	    "codec is SNAPPY or UNCOMPRESSED.";
	image_description.examples = {
	    "SELECT read_parquet_image('train.parquet', 'SNAPPY', 4096, 70000, 65536, 120, 5000)"};
	read_parquet_image.descriptions.push_back(std::move(image_description));
	loader.RegisterFunction(std::move(read_parquet_image));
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
