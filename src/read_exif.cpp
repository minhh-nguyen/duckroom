#include "read_exif.hpp"
#include "exif_parser.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/file_system.hpp"
#include "duckdb/common/open_file_info.hpp"
#include "duckdb/common/typedefs.hpp"
#include "duckdb/common/types.hpp"

namespace duckdb {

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

	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::VARCHAR);
	return_types.push_back(LogicalType::BIGINT);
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
	while (state.next_file < bind_data.file_infos.size() && count < STANDARD_VECTOR_SIZE) {
		auto &file = bind_data.file_infos[state.next_file];
		filename_col.Append(Value(file.path));

		// Open the file for reading
		auto handle = fs.OpenFile(file, FileFlags::FILE_FLAGS_READ);
		idx_t file_size = handle->GetFileSize();

		idx_t bytes_to_read = MinValue<idx_t>(file_size, 65536);
		vector<uint8_t> buffer(bytes_to_read);
		handle->Read(buffer.data(), bytes_to_read, 0);

		// Look at the magic bytes first; each format has its own parser after that
		string format = DetectFormat(buffer.data(), buffer.size());

		// The device is NULL when the file is not a JPEG or has no EXIF Model tag
		string model;
		if (format == "jpeg" && ReadExifModel(buffer.data(), buffer.size(), model)) {
			device_col.Append(Value(model));
		} else {
			device_col.Append(Value());
		}
		size_col.Append(Value::BIGINT(NumericCast<int64_t>(file_size)));
		format_col.Append(format.empty() ? Value() : Value(format));

		state.next_file++;
		count++;
	}
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
