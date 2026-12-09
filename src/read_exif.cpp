#include "read_exif.hpp"

#include "duckdb/common/exception.hpp"
#include "duckdb/common/file_system.hpp"

namespace duckdb {

// What bind finds out, once per query. Read-only after bind.
struct ReadExifBindData : public TableFunctionData {
	// TODO: the list of file paths that match the pattern
};

// What changes while rows are produced: where we are in the file list.
struct ReadExifGlobalState : public GlobalTableFunctionState {
	// TODO: the index of the next file to output
};

// Called once while the query is planned.
static unique_ptr<FunctionData> ReadExifBind(ClientContext &context, TableFunctionBindInput &input,
                                             vector<LogicalType> &return_types, vector<Identifier> &names) {
	// TODO 1: read the pattern argument from input.inputs[0]
	// TODO 2: find the matching files (see duckdb/src/function/table/sniff_csv.cpp:136-137)
	// TODO 3: declare the output column: one VARCHAR named "filename"
	// TODO 4: return a ReadExifBindData that holds the paths
	throw NotImplementedException("read_exif: bind is not written yet");
}

// Called once before the first row is produced.
static unique_ptr<GlobalTableFunctionState> ReadExifInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<ReadExifGlobalState>();
}

// Called again and again; each call fills `output` with the next rows (at most STANDARD_VECTOR_SIZE).
// The query ends when a call outputs 0 rows.
static void ReadExifFunction(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	// TODO 5: get the bind data and the state (see duckdb/src/function/table/repeat.cpp:42-43)
	// TODO 6: write the next filenames into output.data[0] and move the index forward
	// TODO 7: set how many rows this call produced with output.SetChildCardinality(...)
	output.SetChildCardinality(0);
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
