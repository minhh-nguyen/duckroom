#include "read_exif.hpp"
#include "metadata_columns.hpp"

namespace duckdb {

// image_metadata(blob): the same metadata as read_exif, for image bytes that are already in a BLOB
// (a table column, read_blob, a Parquet file). The whole image is there, so there is no read-on step.
static void ImageMetadataFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	for (idx_t row = 0; row < args.size(); row++) {
		Value blob = args.GetValue(0, row);
		if (blob.IsNull()) {
			result.SetValue(row, Value());
			continue;
		}
		auto &bytes = StringValue::Get(blob);
		ImageMetadata metadata;
		string format = ParseImage(reinterpret_cast<const uint8_t *>(bytes.data()), bytes.size(), metadata);
		result.SetValue(row, Value::STRUCT(result.GetType(), MetadataValues(format, metadata)));
	}
}

ScalarFunction GetImageMetadataFunction() {
	return ScalarFunction("image_metadata", {LogicalType::BLOB}, LogicalType::STRUCT(MetadataColumns()),
	                      ImageMetadataFunction);
}

} // namespace duckdb
