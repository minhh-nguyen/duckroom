#include "parquet_pages.hpp"
#include "read_varint.hpp" // chỗ khai báo GetImageMetadataFunction; thêm khai báo hàm mới vào đây
#include "duckdb/common/vector/vector_iterator.hpp"
#include <cstddef>

namespace duckdb {

static void ReadVarintFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto blobs = args.data[0].Values<string_t>();
	auto offsets = args.data[1].Values<int64_t>();
	for (idx_t row = 0; row < args.size(); row++) {
		auto blob = blobs[row];
		auto start = offsets[row];
		if (!blob.IsValid() || !start.IsValid()) {
			result.SetValue(row, Value());
			continue;
		}
		auto &bytes = blob.GetValue();
		int64_t position = start.GetValue();
		if (position < 0 || static_cast<idx_t>(position) > bytes.GetSize()) {
			result.SetValue(row, Value());
			continue;
		}
		size_t offset = static_cast<size_t>(position); // ReadVarint sửa biến này
		uint64_t value;
		if (!ReadVarint(reinterpret_cast<const uint8_t *>(bytes.GetData()), bytes.GetSize(), offset, value)) {
			result.SetValue(row, Value());
			continue;
		}
		result.SetValue(row, Value::UBIGINT(value));
	}
}

ScalarFunction GetReadVarintFunction() {
	return ScalarFunction("read_varint", {LogicalType::BLOB, LogicalType::BIGINT}, LogicalType::UBIGINT,
	                      ReadVarintFunction);
}

} // namespace duckdb
