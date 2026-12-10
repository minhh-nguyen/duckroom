#include "exif_parser.hpp"

#include "utf8proc_wrapper.hpp"

#include <cstring>

namespace duckdb {

// Every PNG file starts with these 8 bytes; 50 4E 47 is the text "PNG".
static const uint8_t PNG_SIGNATURE[8] = {0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A};

string DetectFormat(const uint8_t *data, idx_t size) {
	// JPEG: starts with FF D8 (Start Of Image)
	if (size >= 2 && data[0] == 0xFF && data[1] == 0xD8) {
		return "jpeg";
	}
	// PNG: compare all 8 signature bytes at once
	if (size >= sizeof(PNG_SIGNATURE) && memcmp(data, PNG_SIGNATURE, sizeof(PNG_SIGNATURE)) == 0) {
		return "png";
	}
	return "";
}

// Reads a 2-byte big-endian number ("MM" byte order) starting at data[offset].
// Example: the bytes 00 2A give 42, and 01 44 give 324.
// The caller must check that offset + 2 <= size before calling.
static uint16_t ReadU16BE(const uint8_t *data, idx_t offset) {
	// The first byte is the high part (x 256), the second byte the low part
	return static_cast<uint16_t>((data[offset] << 8) | data[offset + 1]);
}

// Reads a 2-byte number in either byte order: "II" (little-endian) or "MM" (big-endian).
// The caller must check that offset + 2 <= size before calling.
static uint16_t ReadU16(const uint8_t *data, idx_t offset, bool little_endian) {
	if (little_endian) {
		// In "II" order the low byte comes first: 2A 00 gives 42
		return static_cast<uint16_t>(data[offset] | (data[offset + 1] << 8));
	}
	return ReadU16BE(data, offset);
}

// Reads a 4-byte number in either byte order.
// The caller must check that offset + 4 <= size before calling.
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

// Reads an ASCII (type 2) value of an IFD entry into `out`. Returns false when the value is
// missing, runs past the data, or is not valid text.
static bool ReadAsciiEntry(const uint8_t *tiff, idx_t size, idx_t entry, bool little_endian, string &out) {
	uint16_t type = ReadU16(tiff, entry + 2, little_endian);
	idx_t length = ReadU32(tiff, entry + 4, little_endian);
	if (type != 2 || length == 0) {
		return false;
	}
	// Text of 4 bytes or less sits inside the entry; longer text sits at the given offset
	idx_t value_offset = entry + 8;
	if (length > 4) {
		value_offset = ReadU32(tiff, entry + 8, little_endian);
	}
	// Written as a subtraction so a huge `length` cannot overflow the sum
	if (value_offset > size || length > size - value_offset) {
		return false;
	}
	// The text ends with a 0 byte; some cameras also pad it with spaces
	const char *text = reinterpret_cast<const char *>(tiff + value_offset);
	while (length > 0 && (text[length - 1] == '\0' || text[length - 1] == ' ')) {
		length--;
	}
	// A damaged file can hold bytes that are not valid text; DuckDB rejects those in a VARCHAR,
	// which would fail the whole query, so treat them as missing instead
	if (length == 0 || !Utf8Proc::IsValid(text, length)) {
		return false;
	}
	out = string(text, length);
	return true;
}

// Reads the Model (0x0110) and Software (0x0131) tags from a TIFF block (the part of the EXIF
// segment after "Exif\0\0"). Every offset inside the block is counted from its first byte.
static void ReadTiffTags(const uint8_t *tiff, idx_t size, ImageMetadata &result) {
	// TIFF header: byte order (2) + the number 42 (2) + offset of IFD0 (4)
	if (size < 8) {
		return;
	}
	bool little_endian;
	if (tiff[0] == 'I' && tiff[1] == 'I') {
		little_endian = true;
	} else if (tiff[0] == 'M' && tiff[1] == 'M') {
		little_endian = false;
	} else {
		return;
	}
	if (ReadU16(tiff, 2, little_endian) != 42) {
		return;
	}

	// IFD0 starts with the number of entries (2 bytes), then 12 bytes per entry
	idx_t ifd0 = ReadU32(tiff, 4, little_endian);
	if (ifd0 > size || size - ifd0 < 2) {
		return;
	}
	idx_t entry_count = ReadU16(tiff, ifd0, little_endian);

	for (idx_t i = 0; i < entry_count; i++) {
		// Entry layout: tag (2), type (2), count (4), value or offset of the value (4)
		idx_t entry = ifd0 + 2 + i * 12;
		if (entry + 12 > size) {
			return; // the IFD runs past the end of the data
		}
		uint16_t tag = ReadU16(tiff, entry, little_endian);
		if (tag == 0x0110) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.model);
		} else if (tag == 0x0131) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.software);
		}
	}
}

// IPTC source type values are URLs such as
// http://cv.iptc.org/newscodes/digitalsourcetype/trainedAlgorithmicMedia; keep the last part.
static string ShortSourceType(const char *text, idx_t length) {
	idx_t start = 0;
	for (idx_t i = 0; i < length; i++) {
		if (text[i] == '/') {
			start = i + 1;
		}
	}
	return string(text + start, length - start);
}

// Sets `out` to a valid, non-empty source type taken from text[0, length); returns false otherwise.
static bool SetSourceType(const char *text, idx_t length, string &out) {
	if (length == 0 || !Utf8Proc::IsValid(text, length)) {
		return false;
	}
	string value = ShortSourceType(text, length);
	if (value.empty()) {
		return false;
	}
	out = value;
	return true;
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
		length = ReadU16BE(data, header + 1);
		value = header + 3;
	} else {
		return false;
	}
	return value <= size && length <= size - value;
}

// Looks for the C2PA "digitalSourceType" field in a piece of a C2PA manifest.
// The manifest is CBOR: the key is a 17-byte text string (header byte 0x71), and the value is a
// text string. The last match wins: the active manifest comes after the manifests of earlier versions.
static void FindC2paSourceType(const uint8_t *data, idx_t size, string &out) {
	static const char KEY[] = "\x71"
	                          "digitalSourceType";
	const idx_t key_length = sizeof(KEY) - 1;
	for (idx_t pos = 0; pos + key_length < size; pos++) {
		if (memcmp(data + pos, KEY, key_length) != 0) {
			continue;
		}
		idx_t value;
		idx_t length;
		if (ReadCborText(data, size, pos + key_length, value, length)) {
			SetSourceType(reinterpret_cast<const char *>(data + value), length, out);
		}
	}
}

// Sets `out` to text[0, length) when it is valid, non-empty UTF-8.
static void SetText(const uint8_t *text, idx_t length, string &out) {
	auto chars = reinterpret_cast<const char *>(text);
	if (length > 0 && Utf8Proc::IsValid(chars, length)) {
		out = string(chars, length);
	}
}

// How far after the claim_generator_info key we look for its "name" key. The value is a map, or
// an array of maps whose first map is the main tool, so "name" is among its first few fields.
static constexpr idx_t GENERATOR_NAME_WINDOW = 64;

// Looks for the tool that wrote a C2PA claim, in a piece of a C2PA manifest. Newer claims hold
// claim_generator_info, a map with a "name" (key header 0x74, 20 bytes); older claims hold
// claim_generator, one text such as "Adobe_Photoshop/24.0 c2pa-rs/0.16" (key header 0x6F, 15 bytes).
// As with the source type, the last match of each wins.
static void FindC2paGenerator(const uint8_t *data, idx_t size, string &info_name, string &claim_generator) {
	// The header byte is a separate literal so that the hex escape does not swallow the 'c'
	static const char INFO_KEY[] = "\x74"
	                               "claim_generator_info";
	static const char TEXT_KEY[] = "\x6f"
	                               "claim_generator";
	static const char NAME_KEY[] = "\x64"
	                               "name";
	const idx_t info_length = sizeof(INFO_KEY) - 1;
	const idx_t text_length = sizeof(TEXT_KEY) - 1;
	const idx_t name_length = sizeof(NAME_KEY) - 1;
	idx_t value;
	idx_t length;
	for (idx_t pos = 0; pos + text_length < size; pos++) {
		if (pos + info_length < size && memcmp(data + pos, INFO_KEY, info_length) == 0) {
			idx_t start = pos + info_length;
			idx_t window_end = MinValue<idx_t>(size, start + GENERATOR_NAME_WINDOW);
			for (idx_t name = start; name + name_length < window_end; name++) {
				if (memcmp(data + name, NAME_KEY, name_length) == 0) {
					if (ReadCborText(data, size, name + name_length, value, length)) {
						SetText(data + value, length, info_name);
					}
					break;
				}
			}
		} else if (memcmp(data + pos, TEXT_KEY, text_length) == 0 &&
		           ReadCborText(data, size, pos + text_length, value, length)) {
			SetText(data + value, length, claim_generator);
		}
	}
}

// Looks for IPTC DigitalSourceType in an XMP packet (XML text). It is written either as an
// attribute, Iptc4xmpExt:DigitalSourceType="...", or as an element, <Iptc4xmpExt:DigitalSourceType>...<.
static void FindXmpSourceType(const uint8_t *data, idx_t size, string &out) {
	static const char KEY[] = "DigitalSourceType";
	const idx_t key_length = sizeof(KEY) - 1;
	for (idx_t pos = 0; pos + key_length + 1 < size; pos++) {
		if (memcmp(data + pos, KEY, key_length) != 0) {
			continue;
		}
		idx_t value = pos + key_length;
		char end_char;
		if (data[value] == '=' && value + 1 < size && data[value + 1] == '"') {
			value += 2;
			end_char = '"';
		} else if (data[value] == '>') {
			value += 1;
			end_char = '<';
		} else {
			continue; // for example the closing tag </Iptc4xmpExt:DigitalSourceType>
		}
		idx_t end = value;
		while (end < size && data[end] != end_char) {
			end++;
		}
		if (end == size) {
			return; // the value runs past the data
		}
		if (SetSourceType(reinterpret_cast<const char *>(data + value), end - value, out)) {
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

// Checks whether an APP11 segment holds the start of a C2PA manifest store. The content is a
// JPEG XT box: "JP" (2), box instance (2), sequence number (4), then a JUMBF superbox: length (4),
// "jumb" (4), and its description box: length (4), "jumd" (4), and a type id that starts with "c2pa".
static bool IsC2paStart(const uint8_t *content, idx_t length) {
	return length >= 8 && content[0] == 'J' && content[1] == 'P' && IsC2paJumbf(content + 8, length - 8);
}

bool ReadJpegMetadata(const uint8_t *data, idx_t size, ImageMetadata &result) {
	// A JPEG starts with FF D8 (Start Of Image)
	if (size < 2 || data[0] != 0xFF || data[1] != 0xD8) {
		return false;
	}

	static const char EXIF_ID[6] = {'E', 'x', 'i', 'f', '\0', '\0'};
	static const char XMP_ID[] = "http://ns.adobe.com/xap/1.0/";
	const idx_t xmp_id_length = sizeof(XMP_ID); // including the 0 byte that ends it
	bool in_c2pa = false;                       // true after the first segment of a C2PA store
	string xmp_source_type;
	string generator_info_name;  // from claim_generator_info
	string generator_claim_text; // from claim_generator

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

		idx_t length = ReadU16BE(data, pos + 2);
		if (length < 2) {
			break;
		}
		idx_t content = pos + 4;
		idx_t segment_end = pos + 2 + length;
		// The segment may end past our buffer: tell the caller how much to read, and use what we have
		bool truncated = segment_end > size;
		idx_t content_end = truncated ? size : segment_end;
		idx_t content_length = content_end - content;

		if (marker == 0xE1 && content_length >= 6 && memcmp(data + content, EXIF_ID, 6) == 0) {
			// APP1 with "Exif\0\0": a TIFF block with the camera tags
			if (result.model.empty() && result.software.empty()) {
				ReadTiffTags(data + content + 6, content_length - 6, result);
			}
		} else if (marker == 0xE1 && content_length >= xmp_id_length &&
		           memcmp(data + content, XMP_ID, xmp_id_length) == 0) {
			// APP1 with the XMP namespace: an XML packet
			FindXmpSourceType(data + content + xmp_id_length, content_length - xmp_id_length, xmp_source_type);
		} else if (marker == 0xEB && content_length >= 2 && data[content] == 'J' && data[content + 1] == 'P') {
			// APP11 with "JP": a piece of a JUMBF box; C2PA stores its manifests this way
			if (IsC2paStart(data + content, content_length)) {
				result.has_c2pa = true;
				in_c2pa = true;
			}
			if (in_c2pa) {
				// A field split across two segments is missed; see FindC2paSourceType
				FindC2paSourceType(data + content, content_length, result.source_type);
				FindC2paGenerator(data + content, content_length, generator_info_name, generator_claim_text);
			}
		}

		if (truncated) {
			result.bytes_needed = segment_end;
			break;
		}
		pos = segment_end;
	}

	// The signed C2PA manifest is the stronger claim, so XMP only fills in when C2PA has none
	if (result.source_type.empty()) {
		result.source_type = xmp_source_type;
	}
	// claim_generator_info names the tool alone; claim_generator also packs in versions and libraries
	result.generator = generator_info_name.empty() ? generator_claim_text : generator_info_name;
	return true;
}

// Reads an iTXt chunk and, when it holds XMP, looks for the source type in it. An iTXt chunk is:
// keyword, 0, compression flag (1), compression method (1), language tag, 0, translated keyword,
// 0, then the text. XMP uses the keyword "XML:com.adobe.xmp" and is almost never compressed;
// compressed text is skipped.
static void ReadPngXmp(const uint8_t *data, idx_t size, string &out) {
	static const char XMP_KEYWORD[] = "XML:com.adobe.xmp";
	const idx_t keyword_length = sizeof(XMP_KEYWORD); // including the 0 byte that ends it
	if (size < keyword_length + 2 || memcmp(data, XMP_KEYWORD, keyword_length) != 0) {
		return;
	}
	idx_t pos = keyword_length;
	if (data[pos] != 0) {
		return; // compressed (zlib)
	}
	pos += 2; // compression flag and method
	// Skip the language tag and the translated keyword, each ended by a 0 byte
	for (int field = 0; field < 2; field++) {
		const void *end = memchr(data + pos, 0, size - pos);
		if (!end) {
			return;
		}
		pos = static_cast<idx_t>(static_cast<const uint8_t *>(end) - data) + 1;
	}
	FindXmpSourceType(data + pos, size - pos, out);
}

bool ReadPngMetadata(const uint8_t *data, idx_t size, ImageMetadata &result) {
	if (size < sizeof(PNG_SIGNATURE) || memcmp(data, PNG_SIGNATURE, sizeof(PNG_SIGNATURE)) != 0) {
		return false;
	}

	static const char EXIF_ID[6] = {'E', 'x', 'i', 'f', '\0', '\0'};
	string xmp_source_type;
	string generator_info_name;  // from claim_generator_info
	string generator_claim_text; // from claim_generator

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
		if (memcmp(type, "eXIf", 4) == 0˝) {
			// A TIFF block, as after "Exif\0\0" in a JPEG; some writers keep that prefix
			if (length >= 6 && memcmp(chunk, EXIF_ID, 6) == 0) {
				ReadTiffTags(chunk + 6, length - 6, result);
			} else {
				ReadTiffTags(chunk, length, result);
			}
		} else if (memcmp(type, "iTXt", 4) == 0) {
			ReadPngXmp(chunk, length, xmp_source_type);
		} else if (memcmp(type, "caBX", 4) == 0) {
			// The whole C2PA manifest store, one JUMBF box, in a single chunk
			if (IsC2paJumbf(chunk, length)) {
				result.has_c2pa = true;
				FindC2paSourceType(chunk, length, result.source_type);
				FindC2paGenerator(chunk, length, generator_info_name, generator_claim_text);
			}
		}
		pos = content + length + 4;
	}

	// As in a JPEG: the signed C2PA manifest wins over XMP, and claim_generator_info over claim_generator
	if (result.source_type.empty()) {
		result.source_type = xmp_source_type;
	}
	result.generator = generator_info_name.empty() ? generator_claim_text : generator_info_name;
	return true;
}

} // namespace duckdb
