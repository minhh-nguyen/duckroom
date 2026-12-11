// Reads a C2PA manifest store (Content Credentials): a JUMBF box whose fields are CBOR.

#include "metadata_blocks.hpp"

namespace duckdb {

// Checks whether `jumbf` starts a C2PA manifest store: a JUMBF superbox, length (4) and "jumb" (4),
// whose description box, length (4) and "jumd" (4), has a type id that starts with "c2pa".
bool IsC2paJumbf(const uint8_t *jumbf, idx_t length) {
	return length >= 20 && memcmp(jumbf + 4, "jumb", 4) == 0 && memcmp(jumbf + 12, "jumd", 4) == 0 &&
	       memcmp(jumbf + 16, "c2pa", 4) == 0;
}

// Reads the CBOR text string whose header byte is data[header]. The header holds the length:
// 0x60 + n for n < 24, 0x78 n, or 0x79 n n. Sets [value, value + length) to the text and returns
// true when the whole text lies inside the data.
static bool ReadCborText(const uint8_t *data, idx_t size, idx_t header, idx_t &value, idx_t &length) {
	if (header >= size) {
		return false;
	}
	uint8_t first = data[header];
	if (first >= 0x60 && first < 0x78) {
		length = first - 0x60;
		value = header + 1;
	} else if (first == 0x78 && header + 2 <= size) {
		length = data[header + 1];
		value = header + 2;
	} else if (first == 0x79 && header + 3 <= size) {
		length = ReadU16(data, header + 1, false);
		value = header + 3;
	} else {
		return false;
	}
	return value <= size && length <= size - value;
}

// How far after the claim_generator_info key we look for its "name" key. The value is a map, or
// an array of maps whose first map is the main tool, so "name" is among its first few fields.
static constexpr idx_t GENERATOR_NAME_WINDOW = 64;

// Looks for fields in a piece of a C2PA manifest, which is CBOR: each key is a text string whose
// first byte is its header (0x60 + length). The fields are:
//   digitalSourceType:    the IPTC source type, a text
//   claim_generator_info: newer claims; a map, or an array of maps, with the tool's "name"
//   claim_generator:      older claims; one text such as "Adobe_Photoshop/24.0 c2pa-rs/0.16"
// The last match wins: the active manifest comes after the manifests of earlier versions.
// shortcut: a pattern search, not a CBOR decoder; a field split across two pieces is missed.
void ReadC2pa(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found) {
	// The header byte is a separate literal so that the hex escape does not swallow the next letter
	static const char SOURCE_KEY[] = "\x71"
	                                 "digitalSourceType";
	static const char INFO_KEY[] = "\x74"
	                               "claim_generator_info";
	static const char TEXT_KEY[] = "\x6f"
	                               "claim_generator";
	static const char NAME_KEY[] = "\x64"
	                               "name";
	idx_t value;
	idx_t length;
	for (idx_t pos = 0; pos < size; pos++) {
		if (HasKey(data, size, pos, SOURCE_KEY)) {
			if (ReadCborText(data, size, pos + sizeof(SOURCE_KEY) - 1, value, length)) {
				SetSourceType(data + value, length, result.source_type);
			}
		} else if (HasKey(data, size, pos, INFO_KEY)) {
			idx_t start = pos + sizeof(INFO_KEY) - 1;
			idx_t window_end = MinValue<idx_t>(size, start + GENERATOR_NAME_WINDOW);
			for (idx_t name = start; name < window_end; name++) {
				if (HasKey(data, window_end, name, NAME_KEY)) {
					if (ReadCborText(data, size, name + sizeof(NAME_KEY) - 1, value, length)) {
						SetText(data + value, length, found.generator_info_name);
					}
					break;
				}
			}
		} else if (HasKey(data, size, pos, TEXT_KEY) &&
		           ReadCborText(data, size, pos + sizeof(TEXT_KEY) - 1, value, length)) {
			SetText(data + value, length, found.generator_claim_text);
		}
	}
}

} // namespace duckdb
