#include "read_exif.hpp"
#include "exif_parser.hpp"

#include "duckdb/common/file_system.hpp"
#include "duckdb/common/open_file_info.hpp"
#include "duckdb/common/types/timestamp.hpp"

namespace duckdb {

// Most JPEG metadata sits in the first 64 KB, so that is what we read first.
static constexpr idx_t FIRST_READ_BYTES = idx_t(64) * 1024;
// Metadata segments that continue past the first read (C2PA manifests often do) are read up to
// this size; a file whose metadata is larger keeps what fits.
static constexpr idx_t MAX_READ_BYTES = idx_t(4) * 1024 * 1024;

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

// What bind finds out, once per query. Read-only after bind.
struct ReadExifBindData : public TableFunctionData {
	vector<OpenFileInfo> file_infos;
};

// What changes while rows are produced: where we are in the file list.
struct ReadExifGlobalState : public GlobalTableFunctionState {
	idx_t next_file = 0;
};

// Called once while the query is planned.
static unique_ptr<FunctionData> ReadExifBind(ClientContext &context, TableFunctionBindInput &input,
                                             vector<LogicalType> &return_types, vector<Identifier> &names) {
	// The rows of ReadExifFunction must list their values in this order
	names = {"filename", "brand",  "device",   "taken_at", "width",       "height",
	         "size",     "format", "software", "has_c2pa", "source_type", "generator"};
	return_types = {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::TIMESTAMP,
	                LogicalType::INTEGER, LogicalType::INTEGER, LogicalType::BIGINT,  LogicalType::VARCHAR,
	                LogicalType::VARCHAR, LogicalType::BOOLEAN, LogicalType::VARCHAR, LogicalType::VARCHAR};

	auto result = make_uniq<ReadExifBindData>();
	auto &fs = FileSystem::GetFileSystem(context);
	result->file_infos = fs.GlobFiles(input.inputs[0].ToString(), FileGlobOptions::DISALLOW_EMPTY);
	return std::move(result);
}

// Called once before the first row is produced.
static unique_ptr<GlobalTableFunctionState> ReadExifInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<ReadExifGlobalState>();
}

// Called again and again; each call fills `output` with the next rows (at most STANDARD_VECTOR_SIZE).
// The query ends when a call outputs 0 rows.
static void ReadExifFunction(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<ReadExifBindData>();
	auto &state = data_p.global_state->Cast<ReadExifGlobalState>();

	auto &fs = FileSystem::GetFileSystem(context);

	idx_t count = 0;
	while (state.next_file < bind_data.file_infos.size() && count < STANDARD_VECTOR_SIZE) {
		auto &file = bind_data.file_infos[state.next_file];
		auto handle = fs.OpenFile(file, FileFlags::FILE_FLAGS_READ);
		idx_t file_size = handle->GetFileSize();

		idx_t bytes_to_read = MinValue<idx_t>(file_size, FIRST_READ_BYTES);
		vector<uint8_t> buffer(bytes_to_read);
		handle->Read(buffer.data(), bytes_to_read, 0);

		string format = DetectFormat(buffer.data(), buffer.size());

		// Each parser returns false at once for the other format
		auto parse = [](const vector<uint8_t> &bytes, ImageMetadata &metadata) {
			ReadJpegMetadata(bytes.data(), bytes.size(), metadata) ||
			    ReadPngMetadata(bytes.data(), bytes.size(), metadata);
		};
		ImageMetadata metadata;
		parse(buffer, metadata);
		// A metadata segment or chunk ran past what we read: read on (only the missing part) and parse
		// again. Each pass reads at least twice as much, so a large C2PA manifest needs only a few passes.
		while (metadata.bytes_needed > buffer.size() && buffer.size() < file_size && buffer.size() < MAX_READ_BYTES) {
			idx_t old_size = buffer.size();
			idx_t new_size = MinValue<idx_t>(MaxValue<idx_t>(metadata.bytes_needed, old_size * 2),
			                                 MinValue<idx_t>(file_size, MAX_READ_BYTES));
			buffer.resize(new_size);
			handle->Read(buffer.data() + old_size, new_size - old_size, old_size);
			metadata = ImageMetadata();
			parse(buffer, metadata);
		}

		// Empty text means "not found", which is NULL in SQL
		auto text_or_null = [](const string &text) {
			return text.empty() ? Value() : Value(text);
		};
		// 0 means "not found"; a damaged PNG can claim a size that does not fit an INTEGER
		auto pixels_or_null = [](uint32_t pixels) {
			return pixels == 0 || pixels > NumericLimits<int32_t>::Maximum() ? Value()
			                                                                 : Value::INTEGER(int32_t(pixels));
		};
		const Value row[] = {
		    Value(file.path),
		    text_or_null(metadata.make),
		    text_or_null(metadata.model),
		    ExifTimestamp(metadata.taken_at),
		    pixels_or_null(metadata.width),
		    pixels_or_null(metadata.height),
		    Value::BIGINT(NumericCast<int64_t>(file_size)),
		    text_or_null(format),
		    text_or_null(metadata.software),
		    // C2PA is looked for in JPEG and PNG files; other files get NULL (unknown), not false
		    format.empty() ? Value() : Value::BOOLEAN(metadata.has_c2pa),
		    text_or_null(metadata.source_type),
		    text_or_null(metadata.generator),
		};
		D_ASSERT(sizeof(row) / sizeof(row[0]) == output.ColumnCount()); // must match the names in bind
		for (idx_t col = 0; col < output.ColumnCount(); col++) {
			output.data[col].Append(row[col]);
		}

		state.next_file++;
		count++;
	}
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
