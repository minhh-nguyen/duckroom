#define DUCKDB_EXTENSION_MAIN

#include "duckroom_extension.hpp"
#include "duckdb.hpp"
#include "read_exif.hpp"

namespace duckdb {

static void LoadInternal(ExtensionLoader &loader) {
	loader.RegisterFunction(GetReadExifFunction());
	loader.RegisterFunction(GetImageMetadataFunction());
}

void DuckroomExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string DuckroomExtension::Name() {
	return "duckroom";
}

std::string DuckroomExtension::Version() const {
#ifdef EXT_VERSION_DUCKROOM
	return EXT_VERSION_DUCKROOM;
#else
	return "";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(duckroom, loader) {
	duckdb::LoadInternal(loader);
}
}
