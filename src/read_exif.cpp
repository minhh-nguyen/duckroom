#include "read_exif.hpp"
#include "metadata_columns.hpp"

#include "duckdb/common/error_data.hpp"
#include "duckdb/common/file_system.hpp"
#include "duckdb/common/open_file_info.hpp"

#include <atomic>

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

// The columns of a row: filename, size, then the metadata columns.
static constexpr column_t FILENAME_COLUMN = 0;
static constexpr column_t SIZE_COLUMN = 1;
static constexpr column_t FIRST_METADATA_COLUMN = 2;

// Shared by all threads: the columns the query uses, and the next file to read. Several threads run
// ReadExifFunction at once and each takes the next file from here, so no file is read twice.
struct ReadExifGlobalState : public GlobalTableFunctionState {
	ReadExifGlobalState(idx_t file_count, vector<column_t> column_ids_p)
	    : file_count(file_count), column_ids(std::move(column_ids_p)) {
		for (auto column : column_ids) {
			needs_size = needs_size || column == SIZE_COLUMN;
			needs_metadata = needs_metadata || (!IsVirtualColumn(column) && column >= FIRST_METADATA_COLUMN);
		}
	}
	std::atomic<idx_t> next_file {0};
	const idx_t file_count;
	// Projection pushdown: DuckDB lists the columns the query uses, and output.data[i] is column_ids[i].
	// A query that needs no size or metadata never opens a file.
	const vector<column_t> column_ids;
	bool needs_size = false;
	bool needs_metadata = false;

	// Up to one thread per file; DuckDB caps this at its own thread setting
	idx_t MaxThreads() const override {
		return file_count;
	}
};

// Called once while the query is planned.
static unique_ptr<FunctionData> ReadExifBind(ClientContext &context, TableFunctionBindInput &input,
                                             vector<LogicalType> &return_types, vector<Identifier> &names) {
	// Each row is filename, size, then the metadata columns
	names = {"filename", "size"};
	return_types = {LogicalType::VARCHAR, LogicalType::BIGINT};
	for (auto &column : MetadataColumns()) {
		names.emplace_back(column.first);
		return_types.push_back(column.second);
	}

	auto result = make_uniq<ReadExifBindData>();
	auto &fs = FileSystem::GetFileSystem(context);
	result->file_infos = fs.GlobFiles(input.inputs[0].ToString(), FileGlobOptions::DISALLOW_EMPTY);
	return std::move(result);
}

// Called once before the first row is produced.
static unique_ptr<GlobalTableFunctionState> ReadExifInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<ReadExifGlobalState>(input.bind_data->Cast<ReadExifBindData>().file_infos.size(),
	                                      input.column_ids);
}

// Reads the start of an open file and parses its metadata; returns its format ("" when not an image).
static string ReadImage(FileHandle &handle, idx_t file_size, ImageMetadata &metadata) {
	idx_t bytes_to_read = MinValue<idx_t>(file_size, FIRST_READ_BYTES);
	vector<uint8_t> buffer(bytes_to_read);
	handle.Read(buffer.data(), bytes_to_read, 0);

	// HEIC keeps its metadata anywhere in the file; its reader asks for those ranges itself
	ReadFileRange read_range = [&handle](idx_t offset, idx_t length, uint8_t *out) {
		handle.Read(out, length, offset);
	};
	string format = ParseImage(buffer.data(), buffer.size(), metadata, file_size, read_range);
	// A metadata segment or chunk ran past what we read: read on (only the missing part) and parse
	// again. Each pass reads at least twice as much, so a large C2PA manifest needs only a few passes.
	while (metadata.bytes_needed > buffer.size() && buffer.size() < file_size && buffer.size() < MAX_READ_BYTES) {
		idx_t old_size = buffer.size();
		idx_t new_size = MinValue<idx_t>(MaxValue<idx_t>(metadata.bytes_needed, old_size * 2),
		                                 MinValue<idx_t>(file_size, MAX_READ_BYTES));
		buffer.resize(new_size);
		handle.Read(buffer.data() + old_size, new_size - old_size, old_size);
		ParseImage(buffer.data(), buffer.size(), metadata, file_size, read_range);
	}
	return format;
}

// Fills the size and metadata values of one file. A file that cannot be opened or read (no permission,
// removed after the glob) keeps NULLs, as a damaged one does: one such file must not fail a whole folder.
static void ReadFileValues(FileSystem &fs, const OpenFileInfo &file, bool needs_metadata, Value &size,
                           vector<Value> &values) {
	try {
		auto handle = fs.OpenFile(file, FileFlags::FILE_FLAGS_READ);
		idx_t file_size = handle->GetFileSize();
		size = Value::BIGINT(NumericCast<int64_t>(file_size));
		if (needs_metadata) {
			ImageMetadata metadata;
			string format = ReadImage(*handle, file_size, metadata);
			values = MetadataValues(format, metadata);
		}
	} catch (const std::exception &exception) {
		// Compare the error type, not the C++ type: a loaded extension and the program that loads it
		// each have their own IOException, so catching IOException would miss the one thrown here
		if (ErrorData(exception).Type() != ExceptionType::IO) {
			throw;
		}
		if (needs_metadata) {
			values = MetadataValues(string(), ImageMetadata());
		}
	}
}

// Called again and again, by several threads at once; each call fills `output` with the next rows
// (at most STANDARD_VECTOR_SIZE). A thread stops when its call outputs 0 rows. Rows come out in no
// fixed order: use ORDER BY when the order matters.
static void ReadExifFunction(ClientContext &context, TableFunctionInput &data_p, DataChunk &output) {
	auto &bind_data = data_p.bind_data->Cast<ReadExifBindData>();
	auto &state = data_p.global_state->Cast<ReadExifGlobalState>();
	auto &fs = FileSystem::GetFileSystem(context);

	idx_t count = 0;
	while (count < STANDARD_VECTOR_SIZE) {
		// Take the next file; fetch_add hands each number to exactly one thread
		idx_t file_index = state.next_file.fetch_add(1);
		if (file_index >= state.file_count) {
			break;
		}
		auto &file = bind_data.file_infos[file_index];

		Value size;
		vector<Value> values;
		if (state.needs_size || state.needs_metadata) {
			ReadFileValues(fs, file, state.needs_metadata, size, values);
		}

		for (idx_t i = 0; i < state.column_ids.size(); i++) {
			column_t column = state.column_ids[i];
			if (IsVirtualColumn(column)) {
				// DuckDB 2.0.1 asks for column 0 even for count(*), as read_exif declares no virtual
				// columns; this guard keeps a row id from a later version from indexing past `values`
				continue;
			}
			if (column == FILENAME_COLUMN) {
				output.data[i].Append(Value(file.path));
			} else if (column == SIZE_COLUMN) {
				output.data[i].Append(size);
			} else {
				D_ASSERT(column - FIRST_METADATA_COLUMN < values.size());
				output.data[i].Append(values[column - FIRST_METADATA_COLUMN]);
			}
		}
		count++;
	}
	// Sets the row count even when no column was filled (only virtual columns asked for)
	output.SetChildCardinality(count);
}

TableFunction GetReadExifFunction() {
	TableFunction function("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
	function.projection_pushdown = true;
	return function;
}

} // namespace duckdb
