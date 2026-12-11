#include "exif_parser.hpp"

#include "utf8proc_wrapper.hpp"

#include <cstring>

namespace duckdb {

// Every PNG file starts with these 8 bytes; 50 4E 47 is the text "PNG".
static const uint8_t PNG_SIGNATURE[8] = {0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A};
// An EXIF block starts with these 6 bytes in a JPEG APP1 segment (and in some PNG eXIf chunks).
static const char EXIF_ID[6] = {'E', 'x', 'i', 'f', '\0', '\0'};

string DetectFormat(const uint8_t *data, idx_t size) {
	// JPEG: starts with FF D8 (Start Of Image)
	if (size >= 2 && data[0] == 0xFF && data[1] == 0xD8) {
		return "jpeg";
	}
	if (size >= sizeof(PNG_SIGNATURE) && memcmp(data, PNG_SIGNATURE, sizeof(PNG_SIGNATURE)) == 0) {
		return "png";
	}
	return "";
}

// Reads a 2-byte number: little-endian ("II", 2A 00 = 42) or big-endian ("MM", 00 2A = 42).
// The caller must check that offset + 2 <= size.
static uint16_t ReadU16(const uint8_t *data, idx_t offset, bool little_endian) {
	if (little_endian) {
		return static_cast<uint16_t>(data[offset] | (data[offset + 1] << 8));
	}
	return static_cast<uint16_t>((data[offset] << 8) | data[offset + 1]);
}

// Reads a 4-byte number in either byte order. The caller must check that offset + 4 <= size.
static uint32_t ReadU32(const uint8_t *data, idx_t offset, bool little_endian) {
	uint32_t b0 = data[offset];
	uint32_t b1 = data[offset + 1];
	uint32_t b2 = data[offset + 2];
	uint32_t b3 = data[offset + 3];
	if (little_endian) {
		return b0 | (b1 << 8) | (b2 << 16) | (b3 << 24);
	}
	return (b0 << 24) | (b1 << 16) | (b2 << 8) | b3;
}

// True when `key` (a string literal, without its ending 0 byte) lies at data[pos] and fits in the data.
template <idx_t N>
static bool HasKey(const uint8_t *data, idx_t size, idx_t pos, const char (&key)[N]) {
	return pos <= size && N - 1 <= size - pos && memcmp(data + pos, key, N - 1) == 0;
}

// Sets `out` to text[0, length) when it is valid, non-empty UTF-8, and returns whether it did.
// A damaged file can hold bytes that are not valid text; DuckDB rejects those in a VARCHAR, which
// would fail the whole query, so they count as missing instead.
static bool SetText(const uint8_t *text, idx_t length, string &out) {
	auto chars = reinterpret_cast<const char *>(text);
	if (length == 0 || !Utf8Proc::IsValid(chars, length)) {
		return false;
	}
	out = string(chars, length);
	return true;
}

// IPTC source types are URLs such as http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia;
// sets `out` to the part after the last '/'.
static bool SetSourceType(const uint8_t *text, idx_t length, string &out) {
	string value;
	if (!SetText(text, length, value)) {
		return false;
	}
	auto slash = value.rfind('/');
	if (slash != string::npos) {
		value.erase(0, slash + 1);
	}
	if (value.empty()) {
		return false;
	}
	out = value;
	return true;
}

// Reads an ASCII (type 2) value of an IFD entry into `out`.
static void ReadAsciiEntry(const uint8_t *tiff, idx_t size, idx_t entry, bool little_endian, string &out) {
	uint16_t type = ReadU16(tiff, entry + 2, little_endian);
	idx_t length = ReadU32(tiff, entry + 4, little_endian);
	if (type != 2 || length == 0) {
		return;
	}
	// Text of 4 bytes or less sits inside the entry; longer text sits at the given offset
	idx_t value_offset = length > 4 ? ReadU32(tiff, entry + 8, little_endian) : entry + 8;
	// Written as a subtraction so a huge `length` cannot overflow the sum
	if (value_offset > size || length > size - value_offset) {
		return;
	}
	// The text ends with a 0 byte; some cameras also pad it with spaces
	const uint8_t *text = tiff + value_offset;
	while (length > 0 && (text[length - 1] == '\0' || text[length - 1] == ' ')) {
		length--;
	}
	SetText(text, length, out);
}

// Tags that are collected over several IFDs before they become fields of ImageMetadata.
struct TiffTags {
	string date_time;      // DateTime (0x0132) in IFD0
	string latitude_ref;   // "N" or "S"
	string longitude_ref;  // "E" or "W"
	double latitude = -1;  // degrees, without a sign; -1 when not found
	double longitude = -1; // degrees, without a sign; -1 when not found
};

// The three kinds of IFD we read. IFD0 points to the other two.
enum class IfdKind { IFD0, EXIF, GPS };

// Reads a GPS coordinate: three RATIONALs (type 5), degrees, minutes and seconds, each a 4-byte
// numerator and a 4-byte denominator. 21 deg 1 min 42 s is 21 + 1/60 + 42/3600 = 21.028333.
static void ReadCoordinate(const uint8_t *tiff, idx_t size, idx_t entry, bool little_endian, double &out) {
	if (ReadU16(tiff, entry + 2, little_endian) != 5 || ReadU32(tiff, entry + 4, little_endian) != 3) {
		return;
	}
	idx_t offset = ReadU32(tiff, entry + 8, little_endian);
	if (offset > size || size - offset < 24) {
		return;
	}
	double degrees = 0;
	for (idx_t part = 0; part < 3; part++) {
		uint32_t numerator = ReadU32(tiff, offset + part * 8, little_endian);
		uint32_t denominator = ReadU32(tiff, offset + part * 8 + 4, little_endian);
		if (denominator == 0) {
			return; // written by some devices when they have no position
		}
		static const double UNIT[3] = {1, 60, 3600};
		degrees += double(numerator) / denominator / UNIT[part];
	}
	out = degrees;
}

// Reads the tags we use from one IFD (a table of tags) of a TIFF block. An IFD starts with the
// number of entries (2 bytes), then 12 bytes per entry: tag (2), type (2), count (4), value or
// offset of the value (4). IFD0 holds the camera tags and points to the Exif IFD (0x8769), with the
// capture time, and to the GPS IFD (0x8825), with the position.
static void ReadIfd(const uint8_t *tiff, idx_t size, idx_t ifd, bool little_endian, IfdKind kind, ImageMetadata &result,
                    TiffTags &tags) {
	if (ifd > size || size - ifd < 2) {
		return;
	}
	idx_t exif_ifd = 0;
	idx_t gps_ifd = 0;
	idx_t entry_count = ReadU16(tiff, ifd, little_endian);
	for (idx_t i = 0; i < entry_count; i++) {
		idx_t entry = ifd + 2 + i * 12;
		if (entry + 12 > size) {
			break; // the IFD runs past the end of the data
		}
		uint16_t tag = ReadU16(tiff, entry, little_endian);
		if (kind == IfdKind::EXIF) {
			if (tag == 0x9003) { // DateTimeOriginal: when the photo was taken
				ReadAsciiEntry(tiff, size, entry, little_endian, result.taken_at);
			}
		} else if (kind == IfdKind::GPS) {
			if (tag == 0x0001) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.latitude_ref);
			} else if (tag == 0x0002) {
				ReadCoordinate(tiff, size, entry, little_endian, tags.latitude);
			} else if (tag == 0x0003) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.longitude_ref);
			} else if (tag == 0x0004) {
				ReadCoordinate(tiff, size, entry, little_endian, tags.longitude);
			}
		} else if (tag == 0x010F) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.make);
		} else if (tag == 0x0110) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.model);
		} else if (tag == 0x0131) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.software);
		} else if (tag == 0x0132) { // DateTime: when the file was last changed
			ReadAsciiEntry(tiff, size, entry, little_endian, tags.date_time);
		} else if (tag == 0x8769) {
			exif_ifd = ReadU32(tiff, entry + 8, little_endian);
		} else if (tag == 0x8825) {
			gps_ifd = ReadU32(tiff, entry + 8, little_endian);
		}
	}
	// Followed only from IFD0, so a damaged file cannot make us loop
	if (exif_ifd != 0) {
		ReadIfd(tiff, size, exif_ifd, little_endian, IfdKind::EXIF, result, tags);
	}
	if (gps_ifd != 0) {
		ReadIfd(tiff, size, gps_ifd, little_endian, IfdKind::GPS, result, tags);
	}
}

// Reads the camera tags from a TIFF block (the EXIF data after "Exif\0\0"). Every offset inside
// the block is counted from its first byte.
static void ReadTiffTags(const uint8_t *tiff, idx_t size, ImageMetadata &result) {
	// TIFF header: byte order (2) + the number 42 (2) + offset of IFD0 (4)
	if (size < 8 || tiff[0] != tiff[1] || (tiff[0] != 'I' && tiff[0] != 'M')) {
		return;
	}
	bool little_endian = tiff[0] == 'I';
	if (ReadU16(tiff, 2, little_endian) != 42) {
		return;
	}
	TiffTags tags;
	ReadIfd(tiff, size, ReadU32(tiff, 4, little_endian), little_endian, IfdKind::IFD0, result, tags);
	// The capture time is what people search by; the change time is the best guess without it
	if (result.taken_at.empty()) {
		result.taken_at = tags.date_time;
	}
	// South and west are negative. Without its hemisphere a coordinate could be on either side, and a
	// value out of range is damaged, so both count as no position.
	bool north = tags.latitude_ref == "N";
	bool east = tags.longitude_ref == "E";
	if ((north || tags.latitude_ref == "S") && (east || tags.longitude_ref == "W") && tags.latitude >= 0 &&
	    tags.latitude <= 90 && tags.longitude >= 0 && tags.longitude <= 180) {
		result.has_location = true;
		result.latitude = north ? tags.latitude : -tags.latitude;
		result.longitude = east ? tags.longitude : -tags.longitude;
	}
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

// What a walk over a file collects before it fills ImageMetadata (see Finish).
struct Found {
	string xmp_source_type;
	string generator_info_name;  // from claim_generator_info
	string generator_claim_text; // from claim_generator
};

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
static void ReadC2pa(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found) {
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

// Looks for IPTC DigitalSourceType in an XMP packet (XML text). It is written either as an
// attribute, Iptc4xmpExt:DigitalSourceType="...", or as an element, <Iptc4xmpExt:DigitalSourceType>...<.
static void FindXmpSourceType(const uint8_t *data, idx_t size, string &out) {
	static const char KEY[] = "DigitalSourceType";
	for (idx_t pos = 0; pos < size; pos++) {
		if (!HasKey(data, size, pos, KEY)) {
			continue;
		}
		idx_t value = pos + sizeof(KEY) - 1;
		char end_char;
		if (value + 1 < size && data[value] == '=' && data[value + 1] == '"') {
			value += 2;
			end_char = '"';
		} else if (value < size && data[value] == '>') {
			value += 1;
			end_char = '<';
		} else {
			continue; // for example the closing tag </Iptc4xmpExt:DigitalSourceType>
		}
		auto end = static_cast<const uint8_t *>(memchr(data + value, end_char, size - value));
		if (!end) {
			return; // the value runs past the data
		}
		if (SetSourceType(data + value, static_cast<idx_t>(end - data) - value, out)) {
			return;
		}
	}
}

// Checks whether `jumbf` starts a C2PA manifest store: a JUMBF superbox, length (4) and "jumb" (4),
// whose description box, length (4) and "jumd" (4), has a type id that starts with "c2pa".
static bool IsC2paJumbf(const uint8_t *jumbf, idx_t length) {
	return length >= 20 && memcmp(jumbf + 4, "jumb", 4) == 0 && memcmp(jumbf + 12, "jumd", 4) == 0 &&
	       memcmp(jumbf + 16, "c2pa", 4) == 0;
}

// Combines what a walk found into `result`; returns true for the parsers below.
static bool Finish(ImageMetadata &result, const Found &found) {
	// The signed C2PA manifest is the stronger claim, so XMP only fills in when C2PA has none
	if (result.source_type.empty()) {
		result.source_type = found.xmp_source_type;
	}
	// claim_generator_info names the tool alone; claim_generator also packs in versions and libraries
	result.generator = found.generator_info_name.empty() ? found.generator_claim_text : found.generator_info_name;
	return true;
}

bool ReadJpegMetadata(const uint8_t *data, idx_t size, ImageMetadata &result) {
	if (DetectFormat(data, size) != "jpeg") {
		return false;
	}
	static const char XMP_ID[] = "http://ns.adobe.com/xap/1.0/";
	const idx_t xmp_id_length = sizeof(XMP_ID); // including the 0 byte that ends it
	bool in_c2pa = false;                       // true after the first segment of a C2PA store
	bool exif_read = false;                     // only the first EXIF segment counts
	Found found;

	// After FF D8 comes a list of segments: FF, marker (1 byte), length (2 bytes), content.
	// The length counts itself but not the FF and marker bytes.
	idx_t pos = 2;
	while (pos + 4 <= size) {
		if (data[pos] != 0xFF) {
			break; // not at the start of a segment: the file is damaged
		}
		uint8_t marker = data[pos + 1];
		if (marker == 0xFF) {
			pos++; // FF fill byte before the real marker
			continue;
		}
		if (marker == 0xDA || marker == 0xD9) {
			break; // image data (SOS) or end of image (EOI): metadata comes before these
		}
		if (marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7)) {
			pos += 2; // markers without a length field
			continue;
		}
		idx_t length = ReadU16(data, pos + 2, false);
		if (length < 2) {
			break;
		}
		idx_t content = pos + 4;
		idx_t segment_end = pos + 2 + length;
		// The segment may end past our buffer: tell the caller how much to read, and use what we have
		bool truncated = segment_end > size;
		idx_t content_length = (truncated ? size : segment_end) - content;
		const uint8_t *segment = data + content;

		if (marker == 0xE1 && content_length >= 6 && memcmp(segment, EXIF_ID, 6) == 0) {
			// APP1 with "Exif\0\0": a TIFF block with the camera tags
			if (!exif_read) {
				ReadTiffTags(segment + 6, content_length - 6, result);
				exif_read = true;
			}
		} else if (marker == 0xE1 && content_length >= xmp_id_length && memcmp(segment, XMP_ID, xmp_id_length) == 0) {
			// APP1 with the XMP namespace: an XML packet
			FindXmpSourceType(segment + xmp_id_length, content_length - xmp_id_length, found.xmp_source_type);
		} else if (marker >= 0xC0 && marker <= 0xCF && marker != 0xC4 && marker != 0xC8 && marker != 0xCC &&
		           content_length >= 5) {
			// SOF (Start Of Frame; C4, C8 and CC are other markers): precision (1), height (2), width (2)
			result.height = ReadU16(segment, 1, false);
			result.width = ReadU16(segment, 3, false);
		} else if (marker == 0xEB && content_length >= 2 && segment[0] == 'J' && segment[1] == 'P') {
			// APP11 with "JP": a piece of a JUMBF box, after "JP", box instance (2) and sequence
			// number (4). C2PA stores its manifests this way, often over several segments.
			if (content_length >= 8 && IsC2paJumbf(segment + 8, content_length - 8)) {
				result.has_c2pa = true;
				in_c2pa = true;
			}
			if (in_c2pa) {
				ReadC2pa(segment, content_length, result, found);
			}
		}

		if (truncated) {
			result.bytes_needed = segment_end;
			break;
		}
		pos = segment_end;
	}
	// The data ended between two segments, before the image data: the next header is still unread
	if (pos + 4 > size) {
		result.bytes_needed = pos + 4;
	}
	return Finish(result, found);
}

// Reads an iTXt chunk and, when it holds XMP, looks for the source type in it. An iTXt chunk is:
// keyword, 0, compression flag (1), compression method (1), language tag, 0, translated keyword,
// 0, then the text. XMP uses the keyword "XML:com.adobe.xmp".
static void ReadPngXmp(const uint8_t *data, idx_t size, string &out) {
	static const char XMP_KEYWORD[] = "XML:com.adobe.xmp";
	const idx_t keyword_length = sizeof(XMP_KEYWORD); // including the 0 byte that ends it
	if (size < keyword_length + 2 || memcmp(data, XMP_KEYWORD, keyword_length) != 0) {
		return;
	}
	idx_t pos = keyword_length;
	if (data[pos] != 0) {
		return; // shortcut: compressed (zlib) text is skipped; decompress it if such files turn up
	}
	pos += 2; // compression flag and method
	// Skip the language tag and the translated keyword, each ended by a 0 byte
	for (int field = 0; field < 2; field++) {
		auto end = static_cast<const uint8_t *>(memchr(data + pos, 0, size - pos));
		if (!end) {
			return;
		}
		pos = static_cast<idx_t>(end - data) + 1;
	}
	FindXmpSourceType(data + pos, size - pos, out);
}

bool ReadPngMetadata(const uint8_t *data, idx_t size, ImageMetadata &result) {
	if (DetectFormat(data, size) != "png") {
		return false;
	}
	Found found;

	// After the 8-byte signature comes a list of chunks: length (4, big-endian), type (4 letters),
	// data (length bytes), CRC (4). The length counts only the data, so the next chunk starts
	// 12 + length bytes after this one.
	idx_t pos = sizeof(PNG_SIGNATURE);
	while (size - pos >= 8) {
		idx_t length = ReadU32(data, pos, false);
		const uint8_t *type = data + pos + 4;
		idx_t content = pos + 8;
		if (memcmp(type, "IDAT", 4) == 0 || memcmp(type, "IEND", 4) == 0) {
			break; // image data or end of file: only the metadata before the image is read
		}
		// The chunk (data and CRC) may end past our buffer: tell the caller how much to read
		if (length > size - content || size - content - length < 4) {
			result.bytes_needed = content + length + 4;
			break;
		}

		const uint8_t *chunk = data + content;
		if (memcmp(type, "IHDR", 4) == 0 && length >= 8) {
			// The first chunk: width (4), height (4), then bit depth and other details
			result.width = ReadU32(chunk, 0, false);
			result.height = ReadU32(chunk, 4, false);
		} else if (memcmp(type, "eXIf", 4) == 0) {
			// A TIFF block, as after "Exif\0\0" in a JPEG; some writers keep that prefix
			bool prefixed = length >= 6 && memcmp(chunk, EXIF_ID, 6) == 0;
			ReadTiffTags(chunk + (prefixed ? 6 : 0), length - (prefixed ? 6 : 0), result);
		} else if (memcmp(type, "iTXt", 4) == 0) {
			ReadPngXmp(chunk, length, found.xmp_source_type);
		} else if (memcmp(type, "caBX", 4) == 0 && IsC2paJumbf(chunk, length)) {
			// The whole C2PA manifest store, one JUMBF box, in a single chunk
			result.has_c2pa = true;
			ReadC2pa(chunk, length, result, found);
		}
		pos = content + length + 4;
	}
	// The data ended between two chunks, before the image data: the next header is still unread
	if (size - pos < 8) {
		result.bytes_needed = pos + 8;
	}
	return Finish(result, found);
}

} // namespace duckdb
