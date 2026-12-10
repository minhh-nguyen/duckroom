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

// Looks for the Model tag in a TIFF block (the part of the EXIF segment after "Exif\0\0").
// Every offset inside the block is counted from its first byte, so `tiff` is offset 0.
static bool ReadModelFromTiff(const uint8_t *tiff, idx_t size, string &model) {
	// TIFF header: byte order (2) + the number 42 (2) + offset of IFD0 (4)
	if (size < 8) {
		return false;
	}
	bool little_endian;
	if (tiff[0] == 'I' && tiff[1] == 'I') {
		little_endian = true;
	} else if (tiff[0] == 'M' && tiff[1] == 'M') {
		little_endian = false;
	} else {
		return false;
	}
	if (ReadU16(tiff, 2, little_endian) != 42) {
		return false;
	}

	// IFD0 starts with the number of entries (2 bytes), then 12 bytes per entry
	idx_t ifd0 = ReadU32(tiff, 4, little_endian);
	if (ifd0 > size || size - ifd0 < 2) {
		return false;
	}
	idx_t entry_count = ReadU16(tiff, ifd0, little_endian);

	for (idx_t i = 0; i < entry_count; i++) {
		// Entry layout: tag (2), type (2), count (4), value or offset of the value (4)
		idx_t entry = ifd0 + 2 + i * 12;
		if (entry + 12 > size) {
			return false; // the IFD runs past the end of the data
		}
		uint16_t tag = ReadU16(tiff, entry, little_endian);
		if (tag != 0x0110) {
			continue; // not the Model tag
		}
		uint16_t type = ReadU16(tiff, entry + 2, little_endian);
		idx_t length = ReadU32(tiff, entry + 4, little_endian);
		if (type != 2 || length == 0) {
			return false; // Model must be ASCII text (type 2)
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
		// which would fail the whole query, so treat them as "no model" instead
		if (length == 0 || !Utf8Proc::IsValid(text, length)) {
			return false;
		}
		model = string(text, length);
		return true;
	}
	return false; // IFD0 has no Model tag
}

bool ReadExifModel(const uint8_t *data, idx_t size, string &model) {
	// A JPEG starts with FF D8 (Start Of Image)
	if (size < 2 || data[0] != 0xFF || data[1] != 0xD8) {
		return false;
	}

	// After FF D8 comes a list of segments: FF, marker (1 byte), length (2 bytes), content.
	// The length counts itself but not the FF and marker bytes.
	idx_t pos = 2;
	while (pos + 4 <= size) {
		if (data[pos] != 0xFF) {
			return false; // not at the start of a segment: the file is damaged
		}
		uint8_t marker = data[pos + 1];
		if (marker == 0xFF) {
			pos++; // FF fill byte before the real marker
			continue;
		}
		if (marker == 0xDA || marker == 0xD9) {
			return false; // image data (SOS) or end of image (EOI): metadata comes before these
		}
		if (marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7)) {
			pos += 2; // markers without a length field
			continue;
		}

		idx_t length = ReadU16BE(data, pos + 2);
		if (length < 2) {
			return false;
		}
		idx_t content = pos + 4;
		idx_t segment_end = pos + 2 + length;

		// APP1 (FF E1) holds EXIF when its content starts with "Exif\0\0".
		// Another APP1 (for example XMP) can come first, so keep looking if this one is not EXIF.
		static const char EXIF_ID[6] = {'E', 'x', 'i', 'f', '\0', '\0'};
		if (marker == 0xE1 && content + 6 <= size && memcmp(data + content, EXIF_ID, 6) == 0) {
			// The segment may end past our buffer; parse only the bytes we have
			idx_t tiff_start = content + 6;
			idx_t tiff_end = MinValue<idx_t>(segment_end, size);
			if (tiff_end > tiff_start && ReadModelFromTiff(data + tiff_start, tiff_end - tiff_start, model)) {
				return true;
			}
		}
		pos = segment_end;
	}
	return false; // no EXIF segment with a Model tag in the bytes we read
}

} // namespace duckdb
