#pragma once

#include "duckdb.hpp"
#include "duckdb/function/table_function.hpp"

#include <functional>

namespace duckdb {

// Detects the image format from the first bytes of a file (its "magic bytes").
// Returns "jpeg", "png" or "heic", or an empty string when the format is unknown.
string DetectFormat(const uint8_t *data, idx_t size);

// Turns an EXIF time, "YYYY:MM:DD HH:MM:SS", into a timestamp. Returns false when the text is not a
// valid time (cameras with no clock set write "0000:00:00 00:00:00").
bool TryParseExifTime(const string &text, timestamp_t &result);

// What one pass over the metadata of an image file can tell. Text fields are empty when not found.
struct ImageMetadata {
	//! EXIF Make (0x010F): who made the camera, e.g. "Apple", "NIKON CORPORATION"
	string make;
	//! EXIF Model (0x0110): the camera model, e.g. "iPhone 11"
	string model;
	//! EXIF LensModel (0xA434), e.g. "iPhone 11 back dual wide camera 4.25mm f/1.8"
	string lens;
	//! The first valid one of EXIF DateTimeOriginal (0x9003), DateTimeDigitized (0x9004) and DateTime
	//! (0x0132), as written: "YYYY:MM:DD HH:MM:SS"
	string taken_at;
	//! The offset from UTC of taken_at, as written: "+07:00" (EXIF OffsetTimeOriginal 0x9011,
	//! OffsetTimeDigitized 0x9012 or OffsetTime 0x9010, matching the time used); empty when not found
	string taken_at_offset;
	//! EXIF GPS position in decimal degrees, south and west negative; only set when has_location
	bool has_location = false;
	double latitude = 0;
	double longitude = 0;
	//! EXIF GPS altitude in meters, below sea level negative; only set when has_altitude
	bool has_altitude = false;
	double altitude = 0;
	//! Image size in pixels, from the JPEG SOF segment, the PNG IHDR chunk or the HEIC
	//! ispe property of the primary image; 0 when not found
	uint32_t width = 0;
	uint32_t height = 0;
	//! EXIF Orientation (0x0112): 1 to 8, how to turn the image to show it upright; 0 when not found
	uint32_t orientation = 0;
	//! EXIF ISO (0x8827), aperture as an f-number (0x829D) and exposure time in seconds (0x829A);
	//! 0 when not found
	uint32_t iso = 0;
	double f_number = 0;
	double exposure_time = 0;
	//! EXIF FocalLength (0x920A) in millimeters and FocalLengthIn35mmFilm (0xA405); 0 when not found
	double focal_length = 0;
	uint32_t focal_length_35mm = 0;
	//! EXIF Flash (0x9209): whether the flash fired; only set when has_flash
	bool has_flash = false;
	bool flash_fired = false;
	//! XMP dc:title, dc:subject (the keywords) and the first dc:creator
	string title;
	vector<string> keywords;
	string author;
	//! EXIF Software (0x0131): the program that wrote the file, e.g. "Adobe Photoshop 24.1"
	string software;
	//! true when the file carries a C2PA manifest store (Content Credentials): APP11 segments in a
	//! JPEG, a caBX chunk in a PNG, a uuid box in a HEIC
	bool has_c2pa = false;
	//! IPTC digital source type, e.g. "trainedAlgorithmicMedia" for AI-generated images. Taken from
	//! the C2PA manifest, else from XMP. Read as written in the file: the C2PA signature is not checked.
	string source_type;
	//! The tool that wrote the C2PA manifest, e.g. "Google C2PA Core Generator Library": the first
	//! name in claim_generator_info, else the claim_generator text. Not checked against the signature.
	string generator;
	//! When a metadata segment (JPEG) or chunk (PNG) runs past the end of the data, the number of bytes
	//! from the start of the file needed to read it whole; 0 when everything before the image data
	//! was complete.
	idx_t bytes_needed = 0;
};

// Reads the metadata segments at the start of a JPEG file. Returns false when `data` is not a
// JPEG. Never reads outside data[0, size), so damaged files are safe.
bool ReadJpegMetadata(const uint8_t *data, idx_t size, ImageMetadata &result);
// Reads the metadata chunks of a PNG file (eXIf, iTXt with XMP, caBX with C2PA) up to its first
// image data chunk (IDAT). Returns false when `data` is not a PNG. Never reads outside
// data[0, size), so damaged files are safe.
bool ReadPngMetadata(const uint8_t *data, idx_t size, ImageMetadata &result);

//! Copies the bytes [offset, offset + length) of a file into `out`. Only called for ranges inside the file.
using ReadFileRange = std::function<void(idx_t offset, idx_t length, uint8_t *out)>;

// Reads the EXIF and XMP items, the image size and the C2PA store of a HEIC file (heif_reader.cpp).
// `data` holds the first `size` of its `file_size` bytes; `read_range` reads what lies past them and
// is empty when `data` is the whole image. Returns false when `data` is not HEIC. Never reads outside
// data[0, size), so damaged files are safe.
bool ReadHeifMetadata(const uint8_t *data, idx_t size, idx_t file_size, const ReadFileRange &read_range,
                      ImageMetadata &result);

} // namespace duckdb
