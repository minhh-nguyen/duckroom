#include "read_parquet_image.hpp"
#include "parquet_pages.hpp"

#include "duckdb/common/file_system.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/vector/vector_iterator.hpp"
#include "duckdb/execution/expression_executor_state.hpp"

namespace duckdb {

// One Snappy element of 3 bytes writes at most 64 bytes, so no valid data grows this much.
static constexpr idx_t MAX_SNAPPY_RATIO = 32;

// The arguments of one row, after the checks that need no file.
struct ImageRange {
	idx_t read_offset;
	idx_t read_length;
	idx_t raw_length; // length after decompression
	idx_t skip;       // the image starts here in the decompressed bytes
	idx_t size;
	bool snappy;
};

static ImageRange CheckRange(const string &codec, int64_t read_offset, int64_t read_length, int64_t raw_length,
                             int64_t skip, int64_t size) {
	if (read_offset < 0 || read_length < 0 || raw_length < 0 || skip < 0 || size < 0) {
		throw InvalidInputException("read_parquet_image: offsets and lengths must not be negative");
	}
	ImageRange range;
	range.read_offset = static_cast<idx_t>(read_offset);
	range.read_length = static_cast<idx_t>(read_length);
	range.raw_length = static_cast<idx_t>(raw_length);
	range.skip = static_cast<idx_t>(skip);
	range.size = static_cast<idx_t>(size);
	range.snappy = StringUtil::CIEquals(codec, "SNAPPY");
	if (!range.snappy && !StringUtil::CIEquals(codec, "UNCOMPRESSED")) {
		throw InvalidInputException("read_parquet_image: codec must be SNAPPY or UNCOMPRESSED, not '%s'", codec);
	}
	// Written as a subtraction, so skip + size cannot overflow.
	if (range.skip > range.raw_length || range.size > range.raw_length - range.skip) {
		throw InvalidInputException("read_parquet_image: the image ends after the decompressed bytes");
	}
	if (!range.snappy && range.raw_length != range.read_length) {
		throw InvalidInputException("read_parquet_image: without compression raw_length must equal read_length");
	}
	// Refuse a wrong raw_length before memory is taken for it. A Snappy length also has 32 bits.
	if (range.snappy && (range.raw_length > NumericLimits<uint32_t>::Maximum() ||
	                     range.raw_length / MAX_SNAPPY_RATIO > range.read_length)) {
		throw InvalidInputException("read_parquet_image: raw_length is too large for read_length");
	}
	return range;
}

// Reads the range from an open file and returns the image in it.
static Value ReadImageRange(FileHandle &handle, const string &path, const ImageRange &range) {
	idx_t file_size = handle.GetFileSize();
	if (range.read_offset > file_size || range.read_length > file_size - range.read_offset) {
		throw InvalidInputException("read_parquet_image: the range goes past the end of the file '%s'", path);
	}
	vector<uint8_t> bytes(range.read_length);
	if (range.read_length > 0) {
		handle.Read(bytes.data(), range.read_length, range.read_offset);
	}
	if (range.snappy) {
		vector<uint8_t> raw(range.raw_length);
		if (!SnappyDecompressRange(bytes.data(), bytes.size(), raw.data(), raw.size())) {
			throw InvalidInputException("read_parquet_image: corrupt Snappy data, or a wrong range, in '%s'", path);
		}
		bytes = std::move(raw);
	}
	return Value::BLOB(bytes.data() + range.skip, range.size);
}

static void ReadParquetImageFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto files = args.data[0].Values<string_t>();
	auto codecs = args.data[1].Values<string_t>();
	auto read_offsets = args.data[2].Values<int64_t>();
	auto read_lengths = args.data[3].Values<int64_t>();
	auto raw_lengths = args.data[4].Values<int64_t>();
	auto skips = args.data[5].Values<int64_t>();
	auto sizes = args.data[6].Values<int64_t>();
	auto &fs = FileSystem::GetFileSystem(state.GetContext());

	// The images of a batch often come from the same file, so it is kept open for the next row.
	string open_path;
	unique_ptr<FileHandle> handle;
	for (idx_t row = 0; row < args.size(); row++) {
		auto file = files[row];
		auto codec = codecs[row];
		auto read_offset = read_offsets[row];
		auto read_length = read_lengths[row];
		auto raw_length = raw_lengths[row];
		auto skip = skips[row];
		auto size = sizes[row];
		if (!file.IsValid() || !codec.IsValid() || !read_offset.IsValid() || !read_length.IsValid() ||
		    !raw_length.IsValid() || !skip.IsValid() || !size.IsValid()) {
			result.SetValue(row, Value(LogicalType::BLOB));
			continue;
		}
		auto range = CheckRange(codec.GetValue().GetString(), read_offset.GetValue(), read_length.GetValue(),
		                        raw_length.GetValue(), skip.GetValue(), size.GetValue());
		auto path = file.GetValue().GetString();
		if (!handle || path != open_path) {
			handle = fs.OpenFile(path, FileFlags::FILE_FLAGS_READ);
			open_path = path;
		}
		result.SetValue(row, ReadImageRange(*handle, path, range));
	}
}

ScalarFunction GetReadParquetImageFunction() {
	ScalarFunction function("read_parquet_image",
	                        {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::BIGINT, LogicalType::BIGINT,
	                         LogicalType::BIGINT, LogicalType::BIGINT, LogicalType::BIGINT},
	                        LogicalType::BLOB, ReadParquetImageFunction);
	// The function handles NULL itself; it reads files, so the same arguments can give other bytes.
	function.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING);
	function.SetVolatile();
	function.SetFallible();
	return function;
}

} // namespace duckdb
