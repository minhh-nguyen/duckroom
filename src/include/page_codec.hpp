#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace duckdb {

// The parts of a compressed page that can each be decompressed on their own. Every part but the last
// holds `raw_size` bytes after decompression.
struct PageParts {
	size_t raw_size;
	std::vector<size_t> starts; // where each part begins in the page, and then where the last one ends
};

// One parquet compression method. A new method is one subclass, added to the list in page_codec.cpp.
class PageCodec {
public:
	PageCodec(const char *name_p, int parquet_id_p) : name(name_p), parquet_id(parquet_id_p) {
	}
	virtual ~PageCodec() = default;

	const char *const name; // as parquet writes it, such as "ZSTD"
	const int parquet_id;   // the CompressionCodec number in a parquet footer

	// Decompresses a whole page into exactly raw_size bytes. Returns false when the data does not give
	// them. `raw` must not be null, also when raw_size is 0.
	virtual bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const = 0;

	// Returns the parts of a page. Most methods give one stream, so the page is one part.
	virtual PageParts Split(const uint8_t *page, size_t size, size_t raw_size) const {
		return {raw_size, {0, size}};
	}
	// Decompresses consecutive parts, as Split returned them.
	virtual bool DecompressParts(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const {
		return Decompress(data, size, raw, raw_size);
	}
	// True when the bytes are not compressed, so a value can be read at its own place.
	virtual bool IsStored() const {
		return false;
	}
	// How many times larger the data can get, to refuse a wrong size before memory is taken for it.
	// 0 when the format has no useful bound.
	virtual size_t MaxRatio() const {
		return 0;
	}
};

// Return the method with this parquet number or name (in any case), or null when it is not supported.
const PageCodec *FindPageCodec(int64_t parquet_id);
const PageCodec *FindPageCodec(const std::string &name);
// The supported names, for error messages.
std::string PageCodecNames();

} // namespace duckdb
