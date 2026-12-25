// The parquet compression methods, each with the library DuckDB ships for it.

#include "page_codec.hpp"
#include "parquet_pages.hpp"

#include "duckdb/common/string_util.hpp"

#include "brotli/decode.h"
#include "lz4.hpp"
#include "miniz.hpp"
#include "snappy.h"
#include "zstd.h"

#include <cstring>
#include <limits>

namespace duckdb {

namespace {

// lz4 and miniz take sizes as int
bool FitsInt(size_t size) {
	return size <= static_cast<size_t>(std::numeric_limits<int>::max());
}

class Uncompressed : public PageCodec {
public:
	Uncompressed() : PageCodec("UNCOMPRESSED", 0) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		if (size != raw_size) {
			return false;
		}
		if (size > 0) {
			memcpy(raw, data, size);
		}
		return true;
	}
	bool IsStored() const override {
		return true;
	}
	size_t MaxRatio() const override {
		return 1;
	}
};

class Snappy : public PageCodec {
public:
	Snappy() : PageCodec("SNAPPY", 1) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		auto input = reinterpret_cast<const char *>(data);
		size_t length = 0;
		return duckdb_snappy::GetUncompressedLength(input, size, &length) && length == raw_size &&
		       duckdb_snappy::RawUncompress(input, size, reinterpret_cast<char *>(raw));
	}
	// The 64 KiB fragments of a block, without the length in front of them. A block that cannot be
	// split is one part.
	PageParts Split(const uint8_t *page, size_t size, size_t raw_size) const override {
		std::vector<size_t> starts;
		if (SnappyFragmentStarts(page, size, raw_size, starts)) {
			return {65536, starts};
		}
		size_t prefix = 0;
		uint64_t length;
		ReadVarint(page, size, prefix, length);
		return {raw_size, {prefix, size}};
	}
	bool DecompressParts(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		return raw_size <= std::numeric_limits<uint32_t>::max() &&
		       SnappyDecompressRange(data, size, raw, static_cast<uint32_t>(raw_size));
	}
	// One element of 3 bytes writes at most 64 bytes
	size_t MaxRatio() const override {
		return 32;
	}
};

// Inflates the deflate stream of one GZIP member into raw. Sets how many bytes it read and wrote, and
// returns false when the stream is damaged, ends early or does not fit.
bool InflateMember(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size, size_t &read, size_t &written) {
	duckdb_miniz::mz_stream stream;
	memset(&stream, 0, sizeof(stream));
	if (duckdb_miniz::mz_inflateInit2(&stream, -MZ_DEFAULT_WINDOW_BITS) != duckdb_miniz::MZ_OK) {
		return false;
	}
	stream.next_in = data;
	stream.avail_in = static_cast<unsigned int>(size);
	stream.next_out = raw;
	stream.avail_out = static_cast<unsigned int>(raw_size);
	auto status = duckdb_miniz::mz_inflate(&stream, duckdb_miniz::MZ_FINISH);
	read = stream.total_in;
	written = stream.total_out;
	duckdb_miniz::mz_inflateEnd(&stream);
	return status == duckdb_miniz::MZ_STREAM_END;
}

// Not MiniZStream of DuckDB: before 2.0.1 it does not say how many bytes it wrote.
class Gzip : public PageCodec {
public:
	Gzip() : PageCodec("GZIP", 2) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		if (!FitsInt(size) || !FitsInt(raw_size)) {
			return false;
		}
		// A page is one or more members: a 10 byte header, a deflate stream and an 8 byte footer
		constexpr size_t HEADER_SIZE = 10;
		constexpr size_t FOOTER_SIZE = 8;
		// Flags that put more fields after the header, which this does not skip
		constexpr uint8_t UNSUPPORTED_FLAGS = 0x3F;
		while (size > 0) {
			if (size < HEADER_SIZE || data[0] != 0x1F || data[1] != 0x8B || data[2] != 0x08 ||
			    (data[3] & UNSUPPORTED_FLAGS)) {
				return false;
			}
			data += HEADER_SIZE;
			size -= HEADER_SIZE;
			size_t read = 0;
			size_t written = 0;
			if (!InflateMember(data, size, raw, raw_size, read, written) || size - read < FOOTER_SIZE) {
				return false;
			}
			data += read + FOOTER_SIZE;
			size -= read + FOOTER_SIZE;
			raw += written;
			raw_size -= written;
		}
		return raw_size == 0;
	}
	// The limit of the deflate format
	size_t MaxRatio() const override {
		return 1032;
	}
};

class Brotli : public PageCodec {
public:
	Brotli() : PageCodec("BROTLI", 4) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		size_t length = raw_size;
		return duckdb_brotli::BrotliDecoderDecompress(size, data, &length, raw) ==
		           duckdb_brotli::BROTLI_DECODER_RESULT_SUCCESS &&
		       length == raw_size;
	}
};

// One LZ4 block, without a frame around it.
bool DecompressLz4Block(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) {
	return FitsInt(size) && FitsInt(raw_size) &&
	       duckdb_lz4::LZ4_decompress_safe(reinterpret_cast<const char *>(data), reinterpret_cast<char *>(raw),
	                                       static_cast<int>(size),
	                                       static_cast<int>(raw_size)) == static_cast<int>(raw_size);
}

// Hadoop's framing: for each block its raw length, then chunks that each start with their compressed
// length; both lengths are 4 big-endian bytes.
bool DecompressLz4Hadoop(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) {
	auto read_length = [&](size_t &length) {
		if (size < 4) {
			return false;
		}
		length = (size_t(data[0]) << 24) | (size_t(data[1]) << 16) | (size_t(data[2]) << 8) | size_t(data[3]);
		data += 4;
		size -= 4;
		return true;
	};
	while (size > 0) {
		size_t block;
		if (!read_length(block) || block > raw_size) {
			return false;
		}
		while (block > 0) {
			size_t chunk;
			if (!read_length(chunk) || chunk == 0 || chunk > size || !FitsInt(chunk) || !FitsInt(block)) {
				return false;
			}
			int written =
			    duckdb_lz4::LZ4_decompress_safe(reinterpret_cast<const char *>(data), reinterpret_cast<char *>(raw),
			                                    static_cast<int>(chunk), static_cast<int>(block));
			if (written <= 0) {
				return false;
			}
			data += chunk;
			size -= chunk;
			raw += written;
			raw_size -= written;
			block -= written;
		}
	}
	return raw_size == 0;
}

// The deprecated LZ4 number: Hadoop's framing, or a plain block from early writers.
class Lz4 : public PageCodec {
public:
	Lz4() : PageCodec("LZ4", 5) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		return DecompressLz4Hadoop(data, size, raw, raw_size) || DecompressLz4Block(data, size, raw, raw_size);
	}
	size_t MaxRatio() const override {
		return 255;
	}
};

class Lz4Raw : public PageCodec {
public:
	Lz4Raw() : PageCodec("LZ4_RAW", 7) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		return DecompressLz4Block(data, size, raw, raw_size);
	}
	size_t MaxRatio() const override {
		return 255;
	}
};

class Zstd : public PageCodec {
public:
	Zstd() : PageCodec("ZSTD", 6) {
	}
	bool Decompress(const uint8_t *data, size_t size, uint8_t *raw, size_t raw_size) const override {
		auto length = duckdb_zstd::ZSTD_decompress(raw, raw_size, data, size);
		return !duckdb_zstd::ZSTD_isError(length) && length == raw_size;
	}
};

const Uncompressed UNCOMPRESSED;
const Snappy SNAPPY;
const Gzip GZIP;
const Brotli BROTLI;
const Lz4 LZ4;
const Zstd ZSTD;
const Lz4Raw LZ4_RAW;
// LZO (3) is missing: DuckDB ships no library for it
const PageCodec *const CODECS[] = {&UNCOMPRESSED, &SNAPPY, &GZIP, &BROTLI, &LZ4, &ZSTD, &LZ4_RAW};

} // namespace

const PageCodec *FindPageCodec(int64_t parquet_id) {
	for (auto codec : CODECS) {
		if (codec->parquet_id == parquet_id) {
			return codec;
		}
	}
	return nullptr;
}

const PageCodec *FindPageCodec(const std::string &name) {
	for (auto codec : CODECS) {
		if (StringUtil::CIEquals(name, codec->name)) {
			return codec;
		}
	}
	return nullptr;
}

std::string PageCodecNames() {
	std::string names;
	for (auto codec : CODECS) {
		names += names.empty() ? codec->name : std::string(", ") + codec->name;
	}
	return names;
}

} // namespace duckdb
