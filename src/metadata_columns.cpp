// The SQL side of the metadata: column names and types, and the values of one image.

#include "metadata_columns.hpp"

#include "duckdb/common/string_util.hpp"
#include "duckdb/common/types/interval.hpp"
#include "duckdb/common/types/timestamp.hpp"

namespace duckdb {

// EXIF writes times as "YYYY:MM:DD HH:MM:SS", without a time zone. Turns that into a TIMESTAMP, or
// NULL when the text is not a valid time (cameras with no clock set write "0000:00:00 00:00:00").
static Value ExifTimestamp(string text) {
	if (text.size() < 10 || text[4] != ':' || text[7] != ':') {
		return Value();
	}
	text[4] = '-';
	text[7] = '-';
	timestamp_t result;
	if (Timestamp::TryConvertTimestamp(text.c_str(), text.size(), result, false) != TimestampCastResult::SUCCESS) {
		return Value();
	}
	return Value::TIMESTAMP(result);
}

// Turns a local EXIF time and its offset from UTC, "+HH:MM" or "-HH:MM", into the time in UTC:
// 23:30 at +07:00 is 16:30 UTC. NULL when either is missing or not valid; offsets in use run from
// -12:00 to +14:00, and cameras that do not know the offset write "   :  ".
static Value ExifUtcTimestamp(const string &time, const string &offset) {
	Value local = ExifTimestamp(time);
	if (local.IsNull() || offset.size() != 6 || (offset[0] != '+' && offset[0] != '-') || offset[3] != ':') {
		return Value();
	}
	for (idx_t i : {1, 2, 4, 5}) {
		if (!StringUtil::CharacterIsDigit(offset[i])) {
			return Value();
		}
	}
	int hours = (offset[1] - '0') * 10 + (offset[2] - '0');
	int minutes = (offset[4] - '0') * 10 + (offset[5] - '0');
	if (minutes > 59 || hours * 60 + minutes > 14 * 60) {
		return Value();
	}
	int64_t micros = Interval::MICROS_PER_MINUTE * (hours * 60 + minutes);
	int64_t utc = local.GetValue<timestamp_t>().value + (offset[0] == '+' ? -micros : micros);
	return Value::TIMESTAMP(timestamp_t(utc));
}

child_list_t<LogicalType> MetadataColumns() {
	return {{"brand", LogicalType::VARCHAR},          {"device", LogicalType::VARCHAR},
	        {"lens", LogicalType::VARCHAR},           {"taken_at", LogicalType::TIMESTAMP},
	        {"taken_at_utc", LogicalType::TIMESTAMP}, {"latitude", LogicalType::DOUBLE},
	        {"longitude", LogicalType::DOUBLE},       {"altitude", LogicalType::DOUBLE},
	        {"width", LogicalType::INTEGER},          {"height", LogicalType::INTEGER},
	        {"orientation", LogicalType::INTEGER},    {"iso", LogicalType::INTEGER},
	        {"f_number", LogicalType::DOUBLE},        {"exposure_time", LogicalType::DOUBLE},
	        {"focal_length", LogicalType::DOUBLE},    {"focal_length_35mm", LogicalType::INTEGER},
	        {"flash", LogicalType::BOOLEAN},          {"format", LogicalType::VARCHAR},
	        {"software", LogicalType::VARCHAR},       {"title", LogicalType::VARCHAR},
	        {"author", LogicalType::VARCHAR},         {"keywords", LogicalType::LIST(LogicalType::VARCHAR)},
	        {"has_c2pa", LogicalType::BOOLEAN},       {"source_type", LogicalType::VARCHAR},
	        {"generator", LogicalType::VARCHAR}};
}

string ParseImage(const uint8_t *data, idx_t size, ImageMetadata &metadata, idx_t file_size,
                  const ReadFileRange &read_range) {
	metadata = ImageMetadata();
	// Each parser returns false at once for the other formats
	ReadJpegMetadata(data, size, metadata) || ReadPngMetadata(data, size, metadata) ||
	    ReadHeifMetadata(data, size, file_size, read_range, metadata);
	return DetectFormat(data, size);
}

vector<Value> MetadataValues(const string &format, const ImageMetadata &metadata) {
	// Empty text means "not found", which is NULL in SQL
	auto text_or_null = [](const string &text) {
		return text.empty() ? Value() : Value(text);
	};
	// 0 means "not found"; a damaged file can hold a number that does not fit an INTEGER
	auto number_or_null = [](uint32_t number) {
		return number == 0 || number > NumericLimits<int32_t>::Maximum() ? Value() : Value::INTEGER(int32_t(number));
	};
	auto positive_or_null = [](double number) {
		return number > 0 ? Value::DOUBLE(number) : Value();
	};
	vector<Value> keywords;
	for (auto &keyword : metadata.keywords) {
		keywords.emplace_back(keyword);
	}
	return {
	    text_or_null(metadata.make),
	    text_or_null(metadata.model),
	    text_or_null(metadata.lens),
	    ExifTimestamp(metadata.taken_at),
	    ExifUtcTimestamp(metadata.taken_at, metadata.taken_at_offset),
	    metadata.has_location ? Value::DOUBLE(metadata.latitude) : Value(),
	    metadata.has_location ? Value::DOUBLE(metadata.longitude) : Value(),
	    metadata.has_altitude ? Value::DOUBLE(metadata.altitude) : Value(),
	    number_or_null(metadata.width),
	    number_or_null(metadata.height),
	    // The EXIF standard defines the values 1 to 8 only
	    metadata.orientation <= 8 ? number_or_null(metadata.orientation) : Value(),
	    number_or_null(metadata.iso),
	    positive_or_null(metadata.f_number),
	    positive_or_null(metadata.exposure_time),
	    positive_or_null(metadata.focal_length),
	    number_or_null(metadata.focal_length_35mm),
	    metadata.has_flash ? Value::BOOLEAN(metadata.flash_fired) : Value(),
	    text_or_null(format),
	    text_or_null(metadata.software),
	    text_or_null(metadata.title),
	    text_or_null(metadata.author),
	    keywords.empty() ? Value(LogicalType::LIST(LogicalType::VARCHAR))
	                     : Value::LIST(LogicalType::VARCHAR, std::move(keywords)),
	    // C2PA is looked for in the formats we read; other files get NULL (unknown), not false
	    format.empty() ? Value() : Value::BOOLEAN(metadata.has_c2pa),
	    text_or_null(metadata.source_type),
	    text_or_null(metadata.generator),
	};
}

} // namespace duckdb
