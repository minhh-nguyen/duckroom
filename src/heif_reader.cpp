// Reads HEIC files. HEIC is a list of nested boxes (ISO base media file format): a box is its size
// (4 bytes, big-endian), its type (4 letters) and its content. The "meta" box describes the items
// of the file (the image, the EXIF block, the XMP packet) and where each one lies; their bytes are
// mostly far from it, in the "mdat" box. So this reader asks for the ranges it needs instead of
// reading the file from its start, as the JPEG and PNG parsers do.

#include "metadata_blocks.hpp"

#include <unordered_map>

namespace duckdb {

// The most bytes read past the buffer for one file, and the largest item put together.
static constexpr idx_t MAX_HEIF_BYTES = idx_t(4) * 1024 * 1024;
// A file has a handful of boxes at its top level; the limit stops a damaged file that has millions.
static constexpr idx_t MAX_TOP_LEVEL_BOXES = 64;
// The type of the "uuid" box in which C2PA puts its manifest store.
static const uint8_t C2PA_UUID[16] = {0xD8, 0xFE, 0xC3, 0xD6, 0x1B, 0x0E, 0x48, 0x3C,
                                      0x92, 0x97, 0x58, 0x28, 0x87, 0x7E, 0xC4, 0x81};

// Bytes in memory, read from front to back. Reading past the end gives 0 and sets `ok` to false,
// so a parser can read a whole record and check once.
struct Cursor {
	const uint8_t *data = nullptr;
	idx_t size = 0;
	idx_t pos = 0;
	bool ok = true;

	Cursor() {
	}
	Cursor(const uint8_t *data, idx_t size) : data(data), size(size) {
	}

	idx_t Remaining() const {
		return size - pos;
	}
	// The next `length` bytes, or nullptr when there are fewer
	const uint8_t *Take(idx_t length) {
		if (!ok || length > Remaining()) {
			ok = false;
			return nullptr;
		}
		auto result = data + pos;
		pos += length;
		return result;
	}
	// A big-endian number of `length` bytes (0 to 8); 0 bytes is the number 0
	uint64_t Number(idx_t length) {
		auto bytes = Take(length);
		uint64_t value = 0;
		for (idx_t i = 0; bytes && i < length; i++) {
			value = (value << 8) | bytes[i];
		}
		return value;
	}
	// A 4-letter box or item type
	string Type() {
		auto bytes = Take(4);
		return bytes ? string(reinterpret_cast<const char *>(bytes), 4) : string();
	}
	// The text up to the next 0 byte, or up to the end when there is none
	string Text() {
		auto start = reinterpret_cast<const char *>(data + pos);
		idx_t length = 0;
		while (length < Remaining() && start[length] != '\0') {
			length++;
		}
		string text(start, length);
		pos += length < Remaining() ? length + 1 : length;
		return text;
	}
};

struct BoxHeader {
	string type;
	idx_t header_size = 0;
	idx_t box_size = 0; // header included
};

// Reads the header at the cursor. `available` is the number of bytes from the start of the box to
// the end of what holds it. Returns false when the header or the box does not fit.
static bool ReadBoxHeader(Cursor &cursor, idx_t available, BoxHeader &box) {
	uint64_t size = cursor.Number(4);
	box.type = cursor.Type();
	box.header_size = 8;
	if (size == 1) { // the size is in the next 8 bytes
		size = cursor.Number(8);
		box.header_size = 16;
	} else if (size == 0) { // the box runs to the end
		size = available;
	}
	if (!cursor.ok || size < box.header_size || size > available) {
		return false;
	}
	box.box_size = size;
	return true;
}

// The next box inside `parent`: its type and its content.
static bool NextBox(Cursor &parent, string &type, Cursor &content) {
	if (parent.Remaining() == 0) {
		return false;
	}
	BoxHeader box;
	Cursor header(parent.data + parent.pos, parent.Remaining());
	if (!ReadBoxHeader(header, parent.Remaining(), box)) {
		return false;
	}
	type = box.type;
	content = Cursor(parent.data + parent.pos + box.header_size, box.box_size - box.header_size);
	parent.pos += box.box_size;
	return true;
}

// The file: the buffer that holds its start, and a way to read what lies past it.
class HeifFile {
public:
	HeifFile(const uint8_t *data, idx_t size, idx_t file_size, const ReadFileRange &read_range)
	    : data(data), size(size), file_size(MaxValue<idx_t>(size, file_size)), read_range(read_range) {
	}

	const idx_t &FileSize() const {
		return file_size;
	}

	// The bytes [offset, offset + length), read into `storage` when the buffer does not hold them;
	// nullptr when they are not in the file or more than we read
	const uint8_t *Get(idx_t offset, idx_t length, vector<uint8_t> &storage) {
		return Get(offset, length, storage, budget);
	}
	// The same, counted against another budget of bytes to read
	const uint8_t *Get(idx_t offset, idx_t length, vector<uint8_t> &storage, idx_t &left) {
		if (offset > file_size || length > file_size - offset) {
			return nullptr;
		}
		if (offset <= size && length <= size - offset) {
			return data + offset;
		}
		if (!read_range || length > left) {
			return nullptr;
		}
		left -= length;
		storage.resize(length);
		read_range(offset, length, storage.data());
		return storage.data();
	}

private:
	const uint8_t *data;
	const idx_t size;
	const idx_t file_size;
	const ReadFileRange &read_range;
	idx_t budget = MAX_HEIF_BYTES;
};

// The boxes inside the meta box that we use; a Cursor without data is a box the file does not have.
struct MetaBoxes {
	Cursor pitm; // which item is the image
	Cursor iinf; // the items and their types
	Cursor iloc; // where each item lies
	Cursor iref; // which items describe which
	Cursor iprp; // properties of the items, such as their size in pixels
	Cursor idat; // bytes of items kept inside the meta box
};

struct ItemIds {
	vector<uint32_t> exif;
	vector<uint32_t> xmp;
};

// iinf holds one "infe" box per item: id, protection, type, name, and for a "mime" item its
// content type and encoding.
static ItemIds FindItems(Cursor iinf) {
	ItemIds result;
	auto version = iinf.Number(1);
	iinf.Take(3);                      // flags
	iinf.Number(version == 0 ? 2 : 4); // entry count: the boxes themselves tell where they end
	string type;
	Cursor entry;
	while (iinf.ok && NextBox(iinf, type, entry)) {
		auto entry_version = entry.Number(1);
		entry.Take(3);
		if (type != "infe" || entry_version < 2) {
			continue; // versions 0 and 1 have no item type, and HEIF does not use them
		}
		auto id = static_cast<uint32_t>(entry.Number(entry_version == 2 ? 2 : 4));
		auto protection = entry.Number(2);
		auto item_type = entry.Type();
		if (!entry.ok || protection != 0) {
			continue;
		}
		if (item_type == "Exif") {
			result.exif.push_back(id);
		} else if (item_type == "mime") {
			entry.Text(); // the item name
			auto content_type = entry.Text();
			// shortcut: a compressed (deflate) XMP packet is skipped
			if (content_type == "application/rdf+xml" && entry.Text().empty()) {
				result.xmp.push_back(id);
			}
		}
	}
	return result;
}

// The "cdsc" (content describes) references: for each item that has one, whether it describes the
// primary image.
static std::unordered_map<uint32_t, bool> FindReferences(Cursor iref, uint32_t primary) {
	std::unordered_map<uint32_t, bool> result;
	auto version = iref.Number(1);
	iref.Take(3);
	idx_t id_size = version == 0 ? 2 : 4;
	string type;
	Cursor reference;
	while (iref.ok && NextBox(iref, type, reference)) {
		if (type != "cdsc") {
			continue;
		}
		auto from = static_cast<uint32_t>(reference.Number(id_size));
		auto count = reference.Number(2);
		auto &describes_primary = result[from];
		for (idx_t i = 0; i < count && reference.ok; i++) {
			describes_primary = (reference.Number(id_size) == primary && reference.ok) || describes_primary;
		}
	}
	return result;
}

// A file can carry metadata of other images too, such as the XMP of a depth map: take the item that
// describes the primary image, else the first one that does not say what it describes.
static bool ChooseItem(const vector<uint32_t> &items, const std::unordered_map<uint32_t, bool> &references,
                       uint32_t &item) {
	bool found = false;
	for (auto id : items) {
		auto reference = references.find(id);
		if (reference != references.end() && reference->second) {
			item = id;
			return true;
		}
		if (reference == references.end() && !found) {
			item = id;
			found = true;
		}
	}
	return found;
}

// Appends one piece of an item to `out`. `start` counts from the start of the file, or of idat.
static bool AppendExtent(HeifFile &file, Cursor idat, bool in_idat, uint64_t start, uint64_t length,
                         vector<uint8_t> &out) {
	// A length of 0 means "all of it", which no writer of EXIF or XMP items uses
	if (length == 0 || length > MAX_HEIF_BYTES - out.size()) {
		return false;
	}
	vector<uint8_t> storage;
	const uint8_t *bytes = nullptr;
	if (!in_idat) {
		bytes = file.Get(start, length, storage);
	} else if (start <= idat.size && length <= idat.size - start) {
		bytes = idat.data + start;
	}
	if (!bytes) {
		return false;
	}
	out.insert(out.end(), bytes, bytes + length);
	return true;
}

// Puts the bytes of an item together from the places iloc names. Returns false when the item is not
// listed or a part of it cannot be read.
static bool ReadItem(HeifFile &file, const MetaBoxes &meta, uint32_t item, vector<uint8_t> &out) {
	Cursor iloc = meta.iloc;
	auto version = iloc.Number(1);
	iloc.Take(3);
	// Four 4-bit numbers: how many bytes an offset, a length, a base offset and an index take
	auto sizes = iloc.Number(2);
	idx_t offset_size = (sizes >> 12) & 0xF;
	idx_t length_size = (sizes >> 8) & 0xF;
	idx_t base_size = (sizes >> 4) & 0xF;
	idx_t index_size = version == 0 ? 0 : sizes & 0xF;
	if (version > 2 || offset_size > 8 || length_size > 8 || base_size > 8 || index_size > 8) {
		return false;
	}
	auto item_count = iloc.Number(version == 2 ? 4 : 2);
	for (uint64_t i = 0; i < item_count && iloc.ok; i++) {
		auto id = iloc.Number(version == 2 ? 4 : 2);
		// 0: offsets count from the start of the file; 1: from the start of idat; 2: from another item
		auto method = version == 0 ? 0 : iloc.Number(2) & 0xF;
		auto data_reference = iloc.Number(2); // 0: this file
		auto base = iloc.Number(base_size);
		auto extent_count = iloc.Number(2);
		bool wanted = id == item;
		if (wanted && (method > 1 || data_reference != 0)) {
			return false;
		}
		idx_t extent_size = index_size + offset_size + length_size;
		if (!wanted) {
			iloc.Take(extent_count * extent_size);
			continue;
		}
		idx_t limit = method == 1 ? meta.idat.size : file.FileSize();
		for (uint64_t extent = 0; extent < extent_count; extent++) {
			iloc.Number(index_size);
			auto offset = iloc.Number(offset_size);
			auto length = iloc.Number(length_size);
			// Checked before adding, so base + offset cannot overflow
			if (!iloc.ok || base > limit || offset > limit - base ||
			    !AppendExtent(file, meta.idat, method == 1, base + offset, length, out)) {
				return false;
			}
		}
		return !out.empty();
	}
	return false;
}

// The image size: iprp holds the properties (ipco) and which items have which (ipma, with
// 1-based numbers). The size of an item is its "ispe" property, before any rotation.
static void ReadImageSize(Cursor iprp, uint32_t primary, ImageMetadata &result) {
	vector<pair<string, Cursor>> properties;
	vector<Cursor> associations;
	string type;
	Cursor content;
	while (NextBox(iprp, type, content)) {
		if (type == "ipco") {
			string property_type;
			Cursor property;
			while (NextBox(content, property_type, property)) {
				properties.emplace_back(property_type, property);
			}
		} else if (type == "ipma") {
			associations.push_back(content);
		}
	}
	for (auto ipma : associations) {
		auto version = ipma.Number(1);
		auto flags = ipma.Number(3);
		auto entry_count = ipma.Number(4);
		for (uint64_t i = 0; i < entry_count && ipma.ok; i++) {
			auto item = ipma.Number(version == 0 ? 2 : 4);
			auto count = ipma.Number(1);
			for (uint64_t k = 0; k < count && ipma.ok; k++) {
				// The top bit marks an essential property; the other bits are its number
				idx_t index = flags & 1 ? ipma.Number(2) & 0x7FFF : ipma.Number(1) & 0x7F;
				if (item != primary || index == 0 || index > properties.size() ||
				    properties[index - 1].first != "ispe") {
					continue;
				}
				Cursor ispe = properties[index - 1].second;
				ispe.Take(4); // version and flags
				auto width = static_cast<uint32_t>(ispe.Number(4));
				auto height = static_cast<uint32_t>(ispe.Number(4));
				if (ispe.ok) {
					result.width = width;
					result.height = height;
				}
			}
		}
	}
}

// The content of the top-level meta box: version and flags, then its boxes.
static void ReadMeta(HeifFile &file, Cursor cursor, ImageMetadata &result, Found &found) {
	cursor.Take(4);
	MetaBoxes meta;
	string type;
	Cursor content;
	while (cursor.ok && NextBox(cursor, type, content)) {
		if (type == "pitm") {
			meta.pitm = content;
		} else if (type == "iinf") {
			meta.iinf = content;
		} else if (type == "iloc") {
			meta.iloc = content;
		} else if (type == "iref") {
			meta.iref = content;
		} else if (type == "iprp") {
			meta.iprp = content;
		} else if (type == "idat") {
			meta.idat = content;
		}
	}
	auto version = meta.pitm.Number(1);
	meta.pitm.Take(3);
	auto primary = static_cast<uint32_t>(meta.pitm.Number(version == 0 ? 2 : 4));
	bool has_primary = meta.pitm.ok;

	auto items = FindItems(meta.iinf);
	std::unordered_map<uint32_t, bool> references;
	if (has_primary) {
		references = FindReferences(meta.iref, primary);
		ReadImageSize(meta.iprp, primary, result);
	}

	uint32_t item;
	vector<uint8_t> bytes;
	if (ChooseItem(items.exif, references, item) && ReadItem(file, meta, item, bytes)) {
		// An Exif item starts with the number of bytes (usually 6, "Exif\0\0") before the TIFF block
		Cursor exif(bytes.data(), bytes.size());
		auto skip = exif.Number(4);
		exif.Take(skip);
		if (exif.ok) {
			ReadTiffTags(exif.data + exif.pos, exif.Remaining(), result);
		}
	}
	bytes.clear();
	if (ChooseItem(items.xmp, references, item) && ReadItem(file, meta, item, bytes)) {
		ReadXmp(bytes.data(), bytes.size(), result, found);
	}
}

// The content of a C2PA uuid box after the uuid: version and flags (4), a purpose such as
// "manifest" ended by a 0 byte, the offset of a Merkle tree (8), then the manifest store.
static void ReadC2paBox(Cursor box, ImageMetadata &result, Found &found) {
	box.Take(4);
	box.Text();
	box.Take(8);
	if (box.ok && IsC2paJumbf(box.data + box.pos, box.Remaining())) {
		result.has_c2pa = true;
		ReadC2pa(box.data + box.pos, box.Remaining(), result, found);
	}
}

bool ReadHeifMetadata(const uint8_t *data, idx_t size, idx_t file_size, const ReadFileRange &read_range,
                      ImageMetadata &result) {
	if (DetectFormat(data, size) != "heic") {
		return false;
	}
	HeifFile file(data, size, file_size, read_range);
	Found found;
	bool meta_read = false; // only the first meta box counts

	// C2PA stores come before the meta box, so they must not use up what the meta box needs
	idx_t c2pa_budget = MAX_HEIF_BYTES;

	idx_t pos = 0;
	for (idx_t boxes = 0; boxes < MAX_TOP_LEVEL_BOXES && pos < file.FileSize(); boxes++) {
		idx_t available = file.FileSize() - pos;
		idx_t header_length = MinValue<idx_t>(available, 16);
		vector<uint8_t> header_storage;
		auto header = file.Get(pos, header_length, header_storage);
		if (!header) {
			break;
		}
		Cursor cursor(header, header_length);
		BoxHeader box;
		if (!ReadBoxHeader(cursor, available, box)) {
			break;
		}
		idx_t content = pos + box.header_size;
		idx_t length = box.box_size - box.header_size;
		vector<uint8_t> storage;
		if (box.type == "meta" && !meta_read) {
			auto bytes = file.Get(content, length, storage);
			if (bytes) {
				ReadMeta(file, Cursor(bytes, length), result, found);
				meta_read = true;
			}
		} else if (box.type == "uuid" && length >= sizeof(C2PA_UUID)) {
			vector<uint8_t> uuid_storage;
			auto uuid = file.Get(content, sizeof(C2PA_UUID), uuid_storage);
			if (uuid && memcmp(uuid, C2PA_UUID, sizeof(C2PA_UUID)) == 0) {
				// A store larger than we read keeps its start, which tells that there is one
				idx_t store_length = MinValue<idx_t>(length - sizeof(C2PA_UUID), c2pa_budget);
				auto bytes = file.Get(content + sizeof(C2PA_UUID), store_length, storage, c2pa_budget);
				if (bytes) {
					ReadC2paBox(Cursor(bytes, store_length), result, found);
				}
			}
		}
		pos += box.box_size;
	}
	return Finish(result, found);
}

} // namespace duckdb
