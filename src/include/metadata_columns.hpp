#pragma once

#include "duckdb.hpp"
#include "exif_parser.hpp"

namespace duckdb {

// The metadata columns, in order: read_exif returns them after filename and size, image_metadata as
// the fields of a STRUCT. MetadataValues must list its values in this order.
child_list_t<LogicalType> MetadataColumns();

// Parses the bytes of an image (or its start) into `metadata` and returns its format ("" when not an image).
// `file_size` and `read_range` let the HEIC reader reach bytes past `data`; see ReadHeifMetadata.
string ParseImage(const uint8_t *data, idx_t size, ImageMetadata &metadata, idx_t file_size,
                  const ReadFileRange &read_range);

// Turns what the parser found into SQL values, in the order of MetadataColumns.
vector<Value> MetadataValues(const string &format, const ImageMetadata &metadata);

} // namespace duckdb
