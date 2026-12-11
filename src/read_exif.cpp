#include "read_exif.hpp"
#include "metadata_columns.hpp"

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

// What changes while rows are produced: the next file to read. Several threads run
// ReadExifFunction at once and each takes the next file from here, so no file is read twice.
struct ReadExifGlobalState : public GlobalTableFunctionState {
	explicit ReadExifGlobalState(idx_t file_count) : file_count(file_count) {
	}
	std::atomic<idx_t> next_file {0};
	const idx_t file_count;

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
	return make_uniq<ReadExifGlobalState>(input.bind_data->Cast<ReadExifBindData>().file_infos.size());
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
		auto handle = fs.OpenFile(file, FileFlags::FILE_FLAGS_READ);
		idx_t file_size = handle->GetFileSize();

		idx_t bytes_to_read = MinValue<idx_t>(file_size, FIRST_READ_BYTES);
		vector<uint8_t> buffer(bytes_to_read);
		handle->Read(buffer.data(), bytes_to_read, 0);

		ImageMetadata metadata;
		string format = ParseImage(buffer.data(), buffer.size(), metadata);
		// A metadata segment or chunk ran past what we read: read on (only the missing part) and parse
		// again. Each pass reads at least twice as much, so a large C2PA manifest needs only a few passes.
		while (metadata.bytes_needed > buffer.size() && buffer.size() < file_size && buffer.size() < MAX_READ_BYTES) {
			idx_t old_size = buffer.size();
			idx_t new_size = MinValue<idx_t>(MaxValue<idx_t>(metadata.bytes_needed, old_size * 2),
			                                 MinValue<idx_t>(file_size, MAX_READ_BYTES));
			buffer.resize(new_size);
			handle->Read(buffer.data() + old_size, new_size - old_size, old_size);
			ParseImage(buffer.data(), buffer.size(), metadata);
		}

		output.data[0].Append(Value(file.path));
		output.data[1].Append(Value::BIGINT(NumericCast<int64_t>(file_size)));
		auto values = MetadataValues(format, metadata);
		D_ASSERT(values.size() + 2 == output.ColumnCount());
		for (idx_t i = 0; i < values.size(); i++) {
			output.data[i + 2].Append(values[i]);
		}

		count++;
	}
}

TableFunction GetReadExifFunction() {
	return TableFunction("read_exif", {LogicalType::VARCHAR}, ReadExifFunction, ReadExifBind, ReadExifInit);
}

} // namespace duckdb
