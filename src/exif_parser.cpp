// Detects the image format (HEIC is read in heif_reader.cpp) and walks the segments (JPEG) or chunks (PNG) up to the
// image data, handing each metadata block to its reader (tiff_reader.cpp, xmp_reader.cpp, c2pa_reader.cpp).

#include "metadata_blocks.hpp"

namespace duckdb {

// Every PNG file starts with these 8 bytes; 50 4E 47 is the text "PNG".
static const uint8_t PNG_SIGNATURE[8] = {0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A};
// An EXIF block starts with these 6 bytes in a JPEG APP1 segment (and in some PNG eXIf chunks).
static const char EXIF_ID[6] = {'E', 'x', 'i', 'f', '\0', '\0'};

// HEIC files start with a "ftyp" box: size (4), "ftyp", the major brand (4), a version (4), then the
// brands the file is compatible with. AVIF and MP4 files do too, with other brands.
static bool IsHeic(const uint8_t *data, idx_t size) {
	if (size < 12 || memcmp(data + 4, "ftyp", 4) != 0) {
		return false;
	}
	idx_t end = MinValue<idx_t>(size, ReadU32(data, 0, false));
	static const char *const HEIC_BRANDS[] = {"heic", "heix", "heim", "heis", "hevc", "hevx"};
	for (idx_t pos = 8; pos + 4 <= size && (pos == 8 || pos + 4 <= end); pos += 4) {
		if (pos == 12) {
			continue; // the version, not a brand
		}
		for (auto brand : HEIC_BRANDS) {
			if (memcmp(data + pos, brand, 4) == 0) {
				return true;
			}
		}
	}
	return false;
}

string DetectFormat(const uint8_t *data, idx_t size) {
	// JPEG: starts with FF D8 (Start Of Image)
	if (size >= 2 && data[0] == 0xFF && data[1] == 0xD8) {
		return "jpeg";
	}
	if (size >= sizeof(PNG_SIGNATURE) && memcmp(data, PNG_SIGNATURE, sizeof(PNG_SIGNATURE)) == 0) {
		return "png";
	}
	if (IsHeic(data, size)) {
		return "heic";
	}
	return "";
}

bool Finish(ImageMetadata &result, const Found &found) {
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
			ReadXmp(segment + xmp_id_length, content_length - xmp_id_length, result, found);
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

// Reads an iTXt chunk and, when it holds XMP, the fields ReadXmp reads. An iTXt chunk is:
// keyword, 0, compression flag (1), compression method (1), language tag, 0, translated keyword,
// 0, then the text. XMP uses the keyword "XML:com.adobe.xmp".
static void ReadPngXmp(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found) {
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
	ReadXmp(data + pos, size - pos, result, found);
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
			ReadPngXmp(chunk, length, result, found);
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
