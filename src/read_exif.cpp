#include "read_exif.hpp"
#include "exif_parser.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/file_system.hpp"
#include "duckdb/common/open_file_info.hpp"
#include "duckdb/common/typedefs.hpp"
#include "duckdb/common/types.hpp"

namespace duckdb {

// Most JPEG metadata sits in the first 64 KB, so that is what we read first.
static constexpr idx_t FIRST_READ_BYTES = idx_t(64) * 1024;
// Metadata segments that continue past the first read (C2PA manifests often do) are read up to
// this size; a file whose metadata is larger keeps what fits.
static constexpr idx_t MAX_READ_BYTES = idx_t(4) * 1024 * 1024;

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
	auto &fs = FileSystem::GetFileSystem(context);
	string pattern = input.inputs[0].ToString();
	auto files = fs.GlobFiles(pattern, FileGlobOptions::DISALLOW_EMPTY);
	string file_column = "filename";
	names.emplace_back(file_column);

	string device_column = "device"; // the source of the image e.g., iphone11, computer, ...
	names.emplace_back(device_column);

	string file_size = "size";
	names.emplace_back(file_size);

	string format_column = "format"; // e.g. jpeg, png; NULL when the file is not a known image
	names.emplace_back(format_column);

	string software_column = "software"; // the program that wrote the file, e.g. Adobe Photoshop
	names.emplace_back(software_column);

	string c2pa_column = "has_c2pa"; // true when the file carries C2PA Content Credentials
	names.emplace_back(c2pa_column);

	string source_type_column = "source_type"; // IPTC digital source type, e.g. trainedAlgorithmicMedia
	names.emplace_back(source_type_column);

	string generator_column = "generator"; // the tool that wrote the C2PA manifest, e.g. Google's library
	names.emplace_back(generator_column);

	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::BIGINT);
	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::BOOLEAN);
	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::VARCHAR);

	auto result = make_uniq<ReadExifBindData>();
	result->file_infos = std::move(files);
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
	auto &filename_col = output.data[0];
	auto &device_col = output.data[1];
	auto &size_col = output.data[2];
	auto &format_col = output.data[3];
	auto &software_col = output.data[4];
	auto &c2pa_col = output.data[5];
	auto &source_type_col = output.data[6];
	auto &generator_col = output.data[7];
	while (state.next_file < bind_data.file_infos.size() && count < STANDARD_VECTOR_SIZE) {
		auto &file = bind_data.file_infos[state.next_file];
		filename_col.Append(Value(file.path));

		// Open the file for reading
		auto handle = fs.OpenFile(file, FileFlags::FILE_FLAGS_READ);
		idx_t file_size = handle->GetFileSize();

		idx_t bytes_to_read = MinValue<idx_t>(file_size, FIRST_READ_BYTES);
		vector<uint8_t> buffer(bytes_to_read);
		handle->Read(buffer.data(), bytes_to_read, 0);

		// Look at the magic bytes first; each format has its own parser after that
		string format = DetectFormat(buffer.data(), buffer.size());

		// Each format has its own parser; both work on the bytes read so far
		auto parse = [&format](const vector<uint8_t> &bytes, ImageMetadata &metadata) {
			if (format == "jpeg") {
				ReadJpegMetadata(bytes.data(), bytes.size(), metadata);
			} else if (format == "png") {
				ReadPngMetadata(bytes.data(), bytes.size(), metadata);
			}
		};
		ImageMetadata metadata;
		parse(buffer, metadata);
		// A metadata segment or chunk ran past what we read: read on (only the missing part) and parse
		// again. Each pass reads at least twice as much, so a large C2PA manifest needs only a few passes.
		while (metadata.bytes_needed > buffer.size() && buffer.size() < file_size && buffer.size() < MAX_READ_BYTES) {
			idx_t old_size = buffer.size();
			idx_t new_size = MinValue<idx_t>(MaxValue<idx_t>(metadata.bytes_needed, old_size * 2), file_size);
			new_size = MinValue<idx_t>(new_size, MAX_READ_BYTES);
			buffer.resize(new_size);
			handle->Read(buffer.data() + old_size, new_size - old_size, old_size);
			metadata = ImageMetadata();
			parse(buffer, metadata);
		}

		// Empty text means "not found", which is NULL in SQL
		auto text_or_null = [](const string &text) {
			return text.empty() ? Value() : Value(text);
		};
		device_col.Append(text_or_null(metadata.model));
		size_col.Append(Value::BIGINT(NumericCast<int64_t>(file_size)));
		format_col.Append(text_or_null(format));
		software_col.Append(text_or_null(metadata.software));
		// C2PA is looked for in JPEG and PNG files; other files get NULL (unknown), not false
		c2pa_col.Append(format.empty() ? Value() : Value::BOOLEAN(metadata.has_c2pa));
		source_type_col.Append(text_or_null(metadata.source_type));
		generator_col.Append(text_or_null(metadata.generator));

		state.next_file++;
		count++;
	}
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
