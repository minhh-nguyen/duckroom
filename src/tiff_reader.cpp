// Reads the EXIF tags of a TIFF block: IFD0 and the Exif and GPS IFDs it points to.

#include "metadata_blocks.hpp"

#include "duckdb/common/types/timestamp.hpp"

namespace duckdb {

bool TryParseExifTime(const string &text, timestamp_t &result) {
	if (text.size() < 10 || text[4] != ':' || text[7] != ':') {
		return false;
	}
	string iso = text;
	iso[4] = '-';
	iso[7] = '-';
	return Timestamp::TryConvertTimestamp(iso.c_str(), iso.size(), result, false) == TimestampCastResult::SUCCESS;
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
	// The text ends at its first 0 byte (what follows is leftover); some cameras also pad it with spaces or tabs
	const uint8_t *text = tiff + value_offset;
	auto end = static_cast<const uint8_t *>(memchr(text, '\0', length));
	if (end) {
		length = static_cast<idx_t>(end - text);
	}
	while (length > 0 && StringUtil::CharacterIsSpace(static_cast<char>(text[length - 1]))) {
		length--;
	}
	SetText(text, length, out);
}

// Tags that are collected over several IFDs before they become fields of ImageMetadata.
struct TiffTags {
	string date_time_original;  // DateTimeOriginal (0x9003): when the photo was taken
	string date_time_digitized; // DateTimeDigitized (0x9004): when it was stored, the same for a camera
	string date_time;           // DateTime (0x0132) in IFD0: when the file was last changed
	string offset;              // OffsetTime (0x9010): the offset from UTC of DateTime, e.g. "+07:00"
	string offset_original;     // OffsetTimeOriginal (0x9011): the offset from UTC of DateTimeOriginal
	string offset_digitized;    // OffsetTimeDigitized (0x9012): the offset from UTC of DateTimeDigitized
	string latitude_ref;        // "N" or "S"
	string longitude_ref;       // "E" or "W"
	double latitude = -1;       // degrees, without a sign; -1 when not found
	double longitude = -1;      // degrees, without a sign; -1 when not found
	bool below_sea_level = false;
	double altitude = -1; // meters, without a sign; -1 when not found
};

// The three kinds of IFD we read. IFD0 points to the other two.
enum class IfdKind { IFD0, EXIF, GPS };

// Reads `count` RATIONALs (type 5) of an IFD entry into `out`: each is a 4-byte numerator and a
// 4-byte denominator, stored at the offset the entry gives. Returns false when the entry has another
// type or count, runs past the data, or has a denominator of 0 (written by some devices when they
// have no value). A single value is written only on success, so `out` keeps "not found" otherwise.
static bool ReadRationals(const uint8_t *tiff, idx_t size, idx_t entry, bool little_endian, idx_t count, double *out) {
	if (ReadU16(tiff, entry + 2, little_endian) != 5 || ReadU32(tiff, entry + 4, little_endian) != count) {
		return false;
	}
	idx_t offset = ReadU32(tiff, entry + 8, little_endian);
	if (offset > size || size - offset < count * 8) {
		return false;
	}
	for (idx_t i = 0; i < count; i++) {
		uint32_t numerator = ReadU32(tiff, offset + i * 8, little_endian);
		uint32_t denominator = ReadU32(tiff, offset + i * 8 + 4, little_endian);
		if (denominator == 0) {
			return false;
		}
		out[i] = double(numerator) / denominator;
	}
	return true;
}

// Reads a GPS coordinate: three RATIONALs, degrees, minutes and seconds.
// 21 deg 1 min 42 s is 21 + 1/60 + 42/3600 = 21.028333.
static void ReadCoordinate(const uint8_t *tiff, idx_t size, idx_t entry, bool little_endian, double &out) {
	double parts[3];
	if (ReadRationals(tiff, size, entry, little_endian, 3, parts)) {
		out = parts[0] + parts[1] / 60 + parts[2] / 3600;
	}
}

// Reads a whole number stored in the entry itself: a SHORT (type 3, 2 bytes) or a LONG (type 4,
// 4 bytes). Returns 0 for any other type, which every caller treats as "not found".
static uint32_t ReadInlineNumber(const uint8_t *tiff, idx_t entry, bool little_endian) {
	uint16_t type = ReadU16(tiff, entry + 2, little_endian);
	if (ReadU32(tiff, entry + 4, little_endian) == 0) {
		return 0;
	}
	if (type == 3) {
		return ReadU16(tiff, entry + 8, little_endian);
	}
	return type == 4 ? ReadU32(tiff, entry + 8, little_endian) : 0;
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
			if (tag == 0x9003) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.date_time_original);
			} else if (tag == 0x9004) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.date_time_digitized);
			} else if (tag == 0x829A) { // ExposureTime, in seconds
				ReadRationals(tiff, size, entry, little_endian, 1, &result.exposure_time);
			} else if (tag == 0x829D) { // FNumber: the aperture, e.g. 1.8 for f/1.8
				ReadRationals(tiff, size, entry, little_endian, 1, &result.f_number);
			} else if (tag == 0x8827) { // ISOSpeedRatings (PhotographicSensitivity)
				result.iso = ReadInlineNumber(tiff, entry, little_endian);
			} else if (tag == 0xA434) { // LensModel
				ReadAsciiEntry(tiff, size, entry, little_endian, result.lens);
			} else if (tag == 0x9010) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.offset);
			} else if (tag == 0x9011) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.offset_original);
			} else if (tag == 0x9012) {
				ReadAsciiEntry(tiff, size, entry, little_endian, tags.offset_digitized);
			} else if (tag == 0x920A) { // FocalLength, in millimeters
				ReadRationals(tiff, size, entry, little_endian, 1, &result.focal_length);
			} else if (tag == 0xA405) { // FocalLengthIn35mmFilm
				result.focal_length_35mm = ReadInlineNumber(tiff, entry, little_endian);
			} else if (tag == 0x9209 && ReadU16(tiff, entry + 2, little_endian) == 3 &&
			           ReadU32(tiff, entry + 4, little_endian) == 1) {
				// Flash, one SHORT of flags: bit 0 is set when the flash fired
				result.has_flash = true;
				result.flash_fired = (ReadU16(tiff, entry + 8, little_endian) & 1) != 0;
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
			} else if (tag == 0x0005) { // AltitudeRef, a BYTE: 1 means below sea level
				tags.below_sea_level = tiff[entry + 8] == 1;
			} else if (tag == 0x0006) {
				ReadRationals(tiff, size, entry, little_endian, 1, &tags.altitude);
			}
		} else if (tag == 0x010F) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.make);
		} else if (tag == 0x0110) {
			ReadAsciiEntry(tiff, size, entry, little_endian, result.model);
		} else if (tag == 0x0112) { // Orientation: how to turn the image to show it upright
			result.orientation = ReadInlineNumber(tiff, entry, little_endian);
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
void ReadTiffTags(const uint8_t *tiff, idx_t size, ImageMetadata &result) {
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
	// The capture time is what people search by; the change time is the best guess without it. A time
	// that is not valid does not hide the next one. Each time has its own offset tag: never pair one
	// time with another's offset.
	const pair<const string &, const string &> times[] = {{tags.date_time_original, tags.offset_original},
	                                                      {tags.date_time_digitized, tags.offset_digitized},
	                                                      {tags.date_time, tags.offset}};
	for (auto &time : times) {
		timestamp_t parsed;
		if (TryParseExifTime(time.first, parsed)) {
			result.taken_at = time.first;
			result.taken_at_offset = time.second;
			break;
		}
	}
	// South and west are negative. Without its hemisphere a coordinate could be on either side, a value
	// out of range is damaged, and some devices write 0, 0 when they have no position: all count as none.
	bool north = tags.latitude_ref == "N";
	bool east = tags.longitude_ref == "E";
	if ((north || tags.latitude_ref == "S") && (east || tags.longitude_ref == "W") && tags.latitude >= 0 &&
	    tags.latitude <= 90 && tags.longitude >= 0 && tags.longitude <= 180 &&
	    (tags.latitude > 0 || tags.longitude > 0)) {
		result.has_location = true;
		result.latitude = north ? tags.latitude : -tags.latitude;
		result.longitude = east ? tags.longitude : -tags.longitude;
	}
	// Without AltitudeRef the altitude is above sea level, as the EXIF standard says
	if (tags.altitude >= 0) {
		result.has_altitude = true;
		result.altitude = tags.below_sea_level ? -tags.altitude : tags.altitude;
	}
}

} // namespace duckdb
