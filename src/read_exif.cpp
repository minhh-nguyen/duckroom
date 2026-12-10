#include "read_exif.hpp"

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
	// TODO: the index of the next file to output
	idx_t next_file = 0;
};

// Called once while the query is planned.
static unique_ptr<FunctionData> ReadExifBind(ClientContext &context, TableFunctionBindInput &input,
                                             vector<LogicalType> &return_types, vector<Identifier> &names) {
	auto &fs = FileSystem::GetFileSystem(context);
	string pattern = input.inputs[0].ToString();
	auto files = fs.GlobFiles(pattern, FileGlobOptions::DISALLOW_EMPTY);
	string column_name = "filename";
	names.emplace_back(column_name);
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
	// TODO 5: get the bind data and the state (see duckdb/src/function/table/repeat.cpp:42-43)
	auto &bind_data = data_p.bind_data->Cast<ReadExifBindData>();
	auto &state = data_p.global_state->Cast<ReadExifGlobalState>();
	// TODO 6: write the next filenames into output.data[0] and move the index forward
	idx_t count = 0;
	auto &filename_column = output.data[0];
	while (state.next_file < bind_data.file_infos.size() && count < STANDARD_VECTOR_SIZE) {
		auto &file = bind_data.file_infos[state.next_file];
		filename_column.Append(Value(file.path));
		state.next_file++;
		count++;
	}
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
