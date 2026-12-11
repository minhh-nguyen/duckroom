// Reads the fields we use from an XMP packet, the XML text that JPEG and PNG files carry.

#include "metadata_blocks.hpp"
#include "duckdb/common/string_util.hpp"

namespace duckdb {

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

// Replaces the five entities XML predefines, such as &amp; for '&'. &amp; goes last, so "&amp;lt;"
// becomes the text "&lt;", not "<".
// shortcut: numeric references (&#233;) and CDATA stay as written; decode them if such files turn up.
static string DecodeXml(string text) {
	static const pair<string, string> ENTITIES[] = {
	    {"&lt;", "<"}, {"&gt;", ">"}, {"&quot;", "\""}, {"&apos;", "'"}, {"&amp;", "&"}};
	for (auto &entity : ENTITIES) {
		text = StringUtil::Replace(text, entity.first, entity.second);
	}
	return text;
}

// Returns the text of every <rdf:li> item inside <PROPERTY>...</PROPERTY> in an XMP packet.
// Dublin Core lists its values this way: dc:title as an rdf:Alt (one item per language, the
// default first), dc:subject as an rdf:Bag of keywords, dc:creator as an rdf:Seq of authors.
// shortcut: expects the usual "dc" and "rdf" prefixes; a packet that binds other prefixes is missed.
static vector<string> FindXmpList(const string &xmp, const string &property) {
	vector<string> values;
	auto start = xmp.find("<" + property + ">");
	auto end = xmp.find("</" + property + ">", start);
	if (end == string::npos) { // also when start is npos
		return values;
	}
	for (auto item = xmp.find("<rdf:li", start); item < end; item = xmp.find("<rdf:li", item + 1)) {
		auto text = xmp.find('>', item);
		auto text_end = xmp.find('<', text);
		if (text_end > end || xmp[text - 1] == '/') { // past the property, or an empty <rdf:li/>
			continue;
		}
		string value = DecodeXml(xmp.substr(text + 1, text_end - text - 1));
		string valid;
		if (SetText(reinterpret_cast<const uint8_t *>(value.data()), value.size(), valid)) {
			values.push_back(valid);
		}
	}
	return values;
}

// Reads what we use from an XMP packet: the IPTC source type, title, keywords and author.
void ReadXmp(const uint8_t *data, idx_t size, ImageMetadata &result, Found &found) {
	FindXmpSourceType(data, size, found.xmp_source_type);
	string xmp(reinterpret_cast<const char *>(data), size);
	auto titles = FindXmpList(xmp, "dc:title");
	auto authors = FindXmpList(xmp, "dc:creator");
	if (!titles.empty()) {
		result.title = titles[0];
	}
	if (!authors.empty()) {
		result.author = authors[0];
	}
	result.keywords = FindXmpList(xmp, "dc:subject");
}

} // namespace duckdb
