// parquet_image_locations(pattern, column): finds which bytes of a parquet file hold each image, so
// that read_parquet_image can read one image without the rest of its page. It reads the footer and
// the pages of one column itself. python/duckroom/pages.py does the same for the Python index.

#include "read_parquet_image.hpp"
#include "page_codec.hpp"
#include "parquet_pages.hpp"

#include "duckdb/common/crypto/md5.hpp"
#include "duckdb/common/file_system.hpp"
#include "duckdb/common/open_file_info.hpp"
#include "duckdb/common/string_util.hpp"
#include "duckdb/common/unordered_set.hpp"

#include "utf8proc_wrapper.hpp"

#include <cstring>

namespace duckdb {

namespace {

// Numbers from the parquet format.
constexpr int64_t TYPE_BYTE_ARRAY = 6;
constexpr int64_t REPETITION_OPTIONAL = 1;
constexpr int64_t REPETITION_REPEATED = 2;
constexpr int64_t PAGE_DATA = 0;
constexpr int64_t PAGE_DICTIONARY = 2;
constexpr int64_t PAGE_DATA_V2 = 3;
constexpr int64_t ENCODING_PLAIN = 0;
constexpr int64_t PARQUET_UNCOMPRESSED = 0;

// A larger footer is refused: parsing it would take many times its size in memory.
constexpr idx_t MAX_FOOTER_BYTES = idx_t(64) * 1024 * 1024;
// Page headers are usually under 100 bytes; statistics can make one longer, then more is read.
constexpr idx_t PAGE_HEADER_BYTES = 1024;
constexpr int MAX_SCHEMA_DEPTH = 32;

// One leaf of the schema: a column as it is stored.
struct LeafColumn {
	string path; // such as "image.bytes"
	int64_t type;
	bool nullable;
	bool repeated;
};

struct Location {
	string md5;
	const char *codec;
	idx_t read_offset;
	idx_t read_length;
	idx_t raw_length;
	idx_t skip;
	idx_t size;
};

[[noreturn]] void Damaged(const string &path, const char *what) {
	throw InvalidInputException("parquet_image_locations: %s in '%s'", what, path);
}

// Returns a whole number field of a Thrift struct, or `missing`.
int64_t Number(const ThriftValue &value, int16_t id, int64_t missing) {
	auto field = value.Field(id);
	return field ? field->number : missing;
}

// Walks the flat, depth-first schema list from element `next`, and adds the leaves below it.
void ReadSchema(const std::vector<ThriftValue> &schema, idx_t &next, const string &prefix, bool nullable, bool repeated,
                int depth, vector<LeafColumn> &leaves, const string &path) {
	if (next >= schema.size() || depth > MAX_SCHEMA_DEPTH) {
		Damaged(path, "the schema is damaged");
	}
	auto &element = schema[next++];
	string name;
	if (auto field = element.Field(4)) {
		auto chars = reinterpret_cast<const char *>(field->bytes);
		// A damaged name must not reach an error message: DuckDB text has to be valid UTF-8
		name = Utf8Proc::IsValid(chars, field->length) ? string(chars, field->length) : "?";
	}
	int64_t children = Number(element, 5, 0);
	if (depth > 0) { // the root is not part of a column path
		int64_t repetition = Number(element, 3, 0);
		nullable = nullable || repetition == REPETITION_OPTIONAL;
		repeated = repeated || repetition == REPETITION_REPEATED;
		name = prefix.empty() ? name : prefix + "." + name;
	} else {
		name = "";
	}
	if (children <= 0 && depth > 0) {
		leaves.push_back({name, Number(element, 1, -1), nullable, repeated});
		return;
	}
	for (int64_t i = 0; i < children; i++) {
		ReadSchema(schema, next, name, nullable, repeated, depth + 1, leaves, path);
	}
}

// Adds the location of every image in one page. `page` is the page as the file holds it (`compressed`
// bytes), `start` its place in the file, and `raw_size` its length after decompression.
void LocateInPage(const vector<uint8_t> &page, idx_t start, idx_t compressed, idx_t raw_size, const PageCodec &codec,
                  bool levels, unordered_set<string> &seen, vector<Location> &locations, const string &path) {
	PageParts parts {0, {}};
	vector<uint8_t> decompressed;
	const uint8_t *raw = page.data();
	if (!codec.IsStored()) {
		decompressed.resize(raw_size + 1); // never empty: a decompressor must not get a null pointer
		if (!codec.Decompress(page.data(), compressed, decompressed.data(), raw_size)) {
			Damaged(path, "a page is damaged");
		}
		parts = codec.Split(page.data(), compressed, raw_size);
		parts.raw_size = MaxValue<idx_t>(parts.raw_size, 1);
		raw = decompressed.data();
	}
	// Both the levels block and each value start with their length, in 4 little-endian bytes
	auto read_length = [&](idx_t at) {
		if (raw_size - at < 4) {
			Damaged(path, "a page ends inside a value");
		}
		idx_t length =
		    idx_t(raw[at]) | (idx_t(raw[at + 1]) << 8) | (idx_t(raw[at + 2]) << 16) | (idx_t(raw[at + 3]) << 24);
		if (length > raw_size - at - 4) {
			Damaged(path, "a value is longer than its page");
		}
		return length;
	};
	idx_t at = levels ? 4 + read_length(0) : 0;
	while (at < raw_size) {
		idx_t size = read_length(at);
		idx_t value = at + 4;
		at = value + size;

		MD5Context md5;
		md5.Add(raw + value, size);
		Location location;
		location.md5 = md5.FinishHex();
		location.size = size;
		location.codec = codec.name;
		if (codec.IsStored()) {
			location.read_offset = start + value;
			location.read_length = size;
			location.raw_length = size;
			location.skip = 0;
		} else {
			// The parts that hold the value: with most methods, the whole page
			idx_t first = value / parts.raw_size;
			idx_t last = MaxValue<idx_t>(at - 1, value) / parts.raw_size + 1;
			if (last >= parts.starts.size()) {
				continue; // an empty value at the end of the page
			}
			location.read_offset = start + parts.starts[first];
			location.read_length = parts.starts[last] - parts.starts[first];
			location.raw_length = MinValue<idx_t>(last * parts.raw_size, raw_size) - first * parts.raw_size;
			location.skip = value - first * parts.raw_size;
		}
		// Equal images share one location, so that a join on md5 gives one row per image
		if (seen.insert(location.md5).second) {
			locations.push_back(std::move(location));
		}
	}
}

// Reads every page of one column chunk.
void LocateInChunk(ClientContext &context, FileHandle &handle, idx_t file_size, const ThriftValue &chunk, bool levels,
                   unordered_set<string> &seen, vector<Location> &locations, const string &path) {
	auto metadata = chunk.Field(3);
	if (!metadata || chunk.Field(1)) {
		Damaged(path, "a column chunk has no metadata, or lies in another file,");
	}
	auto codec = FindPageCodec(Number(*metadata, 4, -1));
	if (!codec) {
		throw InvalidInputException("parquet_image_locations: '%s' uses a compression other than %s", path,
		                            PageCodecNames());
	}
	int64_t at = Number(*metadata, 9, -1);
	int64_t dictionary = Number(*metadata, 11, 0);
	if (dictionary > 0) {
		at = MinValue<int64_t>(at, dictionary);
	}
	int64_t length = Number(*metadata, 7, -1);
	if (at < 0 || length < 0 || idx_t(at) > file_size || idx_t(length) > file_size - idx_t(at)) {
		Damaged(path, "a column chunk lies outside the file");
	}
	idx_t position = idx_t(at);
	idx_t end = position + idx_t(length);
	vector<uint8_t> buffer;
	while (position < end) {
		context.InterruptCheck();
		ThriftValue header;
		size_t header_size = 0;
		for (idx_t window = PAGE_HEADER_BYTES;; window *= 2) {
			buffer.resize(MinValue<idx_t>(window, end - position));
			handle.Read(buffer.data(), buffer.size(), position);
			header_size = 0;
			if (ReadThriftStruct(buffer.data(), buffer.size(), header_size, header)) {
				break;
			}
			if (buffer.size() == end - position || window >= MAX_FOOTER_BYTES) {
				Damaged(path, "a page header is damaged");
			}
		}
		int64_t kind = Number(header, 1, -1);
		int64_t raw_size = Number(header, 2, -1);
		int64_t compressed = Number(header, 3, -1);
		position += header_size;
		if (kind < 0 || raw_size < 0 || raw_size > NumericLimits<int32_t>::Maximum() || compressed < 0 ||
		    idx_t(compressed) > end - position) {
			Damaged(path, "a page header is damaged");
		}
		// Refuse a wrong size before memory is taken for it
		auto ratio = codec->MaxRatio();
		if (codec->IsStored() ? raw_size != compressed : ratio > 0 && idx_t(raw_size) / ratio > idx_t(compressed)) {
			Damaged(path, "a page does not match its declared size");
		}
		// Data pages with another encoding mostly hold numbers into the dictionary page
		idx_t page_start = position;
		idx_t page_compressed = idx_t(compressed);
		idx_t page_raw = idx_t(raw_size);
		bool plain_data = false;
		bool has_levels = levels;
		const PageCodec *page_codec = codec;
		if (kind == PAGE_DATA) {
			auto details = header.Field(5);
			plain_data = details && Number(*details, 2, -1) == ENCODING_PLAIN;
		} else if (kind == PAGE_DATA_V2) {
			auto details = header.Field(8);
			plain_data = details && Number(*details, 4, -1) == ENCODING_PLAIN;
			if (plain_data) {
				// The levels come first, without a length and never compressed; only the values after
				// them are. A writer keeps a page as it is when compression does not make it smaller:
				// the codec of the column then does not describe that page, so the page has its own.
				int64_t skipped = Number(*details, 5, 0) + Number(*details, 6, 0);
				bool stored = Number(*details, 7, 1) == 0;
				if (skipped < 0 || skipped > compressed) {
					Damaged(path, "the levels of a page are longer than the page");
				}
				if (stored) {
					page_codec = FindPageCodec(PARQUET_UNCOMPRESSED);
				}
				page_start += idx_t(skipped);
				page_compressed -= idx_t(skipped);
				page_raw -= idx_t(skipped);
				has_levels = false;
			}
		}
		if (plain_data || kind == PAGE_DICTIONARY) {
			buffer.resize(page_compressed + 1); // never empty, as above
			if (page_compressed > 0) {
				handle.Read(buffer.data(), page_compressed, page_start);
			}
			LocateInPage(buffer, page_start, page_compressed, page_raw, *page_codec, plain_data && has_levels, seen,
			             locations, path);
		}
		position += idx_t(compressed);
	}
}

// Returns the location of every image of `column` in one file.
vector<Location> LocateInFile(ClientContext &context, FileHandle &handle, const string &column, const string &path) {
	idx_t file_size = handle.GetFileSize();
	// A parquet file ends with the footer, its length (4) and "PAR1"
	uint8_t tail[8];
	if (file_size < 12) {
		Damaged(path, "there is no parquet data");
	}
	handle.Read(tail, 8, file_size - 8);
	idx_t footer_size = idx_t(tail[0]) | (idx_t(tail[1]) << 8) | (idx_t(tail[2]) << 16) | (idx_t(tail[3]) << 24);
	if (memcmp(tail + 4, "PAR1", 4) != 0 || footer_size > file_size - 8) {
		Damaged(path, "there is no parquet data, or it is encrypted,");
	}
	if (footer_size > MAX_FOOTER_BYTES) {
		Damaged(path, "the footer is too large");
	}
	vector<uint8_t> footer(footer_size);
	if (footer_size > 0) {
		handle.Read(footer.data(), footer_size, file_size - 8 - footer_size);
	}
	ThriftValue metadata;
	size_t offset = 0;
	if (!ReadThriftStruct(footer.data(), footer.size(), offset, metadata)) {
		Damaged(path, "the footer is damaged");
	}
	auto schema = metadata.Field(2);
	auto row_groups = metadata.Field(4);
	if (!schema || !row_groups) {
		Damaged(path, "the footer is damaged");
	}
	vector<LeafColumn> leaves;
	idx_t next = 0;
	ReadSchema(schema->items, next, "", false, false, 0, leaves, path);

	idx_t number = 0;
	while (number < leaves.size() && leaves[number].path != column) {
		number++;
	}
	if (number == leaves.size()) {
		vector<string> names;
		for (auto &leaf : leaves) {
			names.push_back(leaf.path);
		}
		throw InvalidInputException("parquet_image_locations: no column '%s' in '%s'; the columns are: %s", column,
		                            path, StringUtil::Join(names, ", "));
	}
	auto &leaf = leaves[number];
	if (leaf.type != TYPE_BYTE_ARRAY || leaf.repeated) {
		throw InvalidInputException("parquet_image_locations: column '%s' is not a BLOB outside of a list", column);
	}

	vector<Location> locations;
	unordered_set<string> seen;
	for (auto &group : row_groups->items) {
		auto columns = group.Field(1);
		if (!columns || columns->items.size() != leaves.size()) {
			Damaged(path, "a row group does not match the schema");
		}
		LocateInChunk(context, handle, file_size, columns->items[number], leaf.nullable, seen, locations, path);
	}
	return locations;
}

struct LocationsBindData : public TableFunctionData {
	vector<OpenFileInfo> files;
	string column;
};

// shortcut: one thread, one file at a time; read files in parallel if many shards make this slow.
struct LocationsState : public GlobalTableFunctionState {
	idx_t next_file = 0;
	string path; // the file the rows in `locations` come from
	vector<Location> locations;
	idx_t next_location = 0;
};

unique_ptr<FunctionData> LocationsBind(ClientContext &context, TableFunctionBindInput &input,
                                       vector<LogicalType> &return_types, vector<Identifier> &names) {
	names = {"filename", "codec", "md5", "read_offset", "read_length", "raw_length", "skip", "size"};
	return_types = {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::BIGINT,
	                LogicalType::BIGINT,  LogicalType::BIGINT,  LogicalType::BIGINT,  LogicalType::BIGINT};
	if (input.inputs[0].IsNull() || input.inputs[1].IsNull()) {
		throw BinderException("parquet_image_locations: the pattern and the column must not be NULL");
	}
	auto result = make_uniq<LocationsBindData>();
	auto &fs = FileSystem::GetFileSystem(context);
	result->files = fs.GlobFiles(input.inputs[0].ToString(), FileGlobOptions::DISALLOW_EMPTY);
	result->column = input.inputs[1].ToString();
	return std::move(result);
}

unique_ptr<GlobalTableFunctionState> LocationsInit(ClientContext &context, TableFunctionInitInput &input) {
	return make_uniq<LocationsState>();
}

void LocationsFunction(ClientContext &context, TableFunctionInput &data, DataChunk &output) {
	auto &bind_data = data.bind_data->Cast<LocationsBindData>();
	auto &state = data.global_state->Cast<LocationsState>();
	while (state.next_location == state.locations.size() && state.next_file < bind_data.files.size()) {
		auto &file = bind_data.files[state.next_file++];
		auto handle = FileSystem::GetFileSystem(context).OpenFile(file, FileFlags::FILE_FLAGS_READ);
		state.path = file.path;
		state.locations = LocateInFile(context, *handle, bind_data.column, state.path);
		state.next_location = 0;
	}

	idx_t count = MinValue<idx_t>(state.locations.size() - state.next_location, STANDARD_VECTOR_SIZE);
	for (idx_t row = 0; row < count; row++) {
		auto &location = state.locations[state.next_location++];
		const Value values[] = {Value(state.path),
		                        Value(location.codec),
		                        Value(location.md5),
		                        Value::BIGINT(NumericCast<int64_t>(location.read_offset)),
		                        Value::BIGINT(NumericCast<int64_t>(location.read_length)),
		                        Value::BIGINT(NumericCast<int64_t>(location.raw_length)),
		                        Value::BIGINT(NumericCast<int64_t>(location.skip)),
		                        Value::BIGINT(NumericCast<int64_t>(location.size))};
		for (idx_t column = 0; column < output.ColumnCount(); column++) {
			output.data[column].Append(values[column]);
		}
	}
	output.SetChildCardinality(count);
}

} // namespace

TableFunction GetParquetImageLocationsFunction() {
	return TableFunction("parquet_image_locations", {LogicalType::VARCHAR, LogicalType::VARCHAR}, LocationsFunction,
	                     LocationsBind, LocationsInit);
}

} // namespace duckdb
