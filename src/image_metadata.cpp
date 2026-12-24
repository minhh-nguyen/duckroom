#include "read_exif.hpp"
#include "metadata_columns.hpp"
#include "duckdb/common/vector/vector_iterator.hpp"

namespace duckdb {

// image_metadata(blob): the same metadata as read_exif, for image bytes that are already in a BLOB
// (a table column, read_blob, a Parquet file). The whole image is there, so there is no read-on step.
static void ImageMetadataFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	// Read each BLOB in place: args.GetValue() would copy the whole image, and the parser only needs its start
	auto blobs = args.data[0].Values<string_t>();
	for (idx_t row = 0; row < args.size(); row++) {
		auto blob = blobs[row];
		if (!blob.IsValid()) {
			result.SetValue(row, Value());
			continue;
		}
		auto &bytes = blob.GetValue();
		ImageMetadata metadata;
		auto data = reinterpret_cast<const uint8_t *>(bytes.GetData());
		string format = ParseImage(data, bytes.GetSize(), metadata, bytes.GetSize(), ReadFileRange());
		result.SetValue(row, Value::STRUCT(result.GetType(), MetadataValues(format, metadata)));
	}
}

ScalarFunction GetImageMetadataFunction() {
	return ScalarFunction("image_metadata", {LogicalType::BLOB}, LogicalType::STRUCT(MetadataColumns()),
	                      ImageMetadataFunction);
}

} // namespace duckdb
