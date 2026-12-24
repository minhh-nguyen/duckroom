cmake_minimum_required(VERSION 3.5)

# Set extension name here
set(TARGET_NAME duckroom)

set(EXTENSION_NAME ${TARGET_NAME}_extension)
set(LOADABLE_EXTENSION_NAME ${TARGET_NAME}_loadable_extension)

project(${TARGET_NAME})

set(CMAKE_CXX_STANDARD
    "17"
    CACHE STRING "C++ standard to enforce")
set(CMAKE_CXX_STANDARD_REQUIRED ON)

include_directories(src/include)
# The compression libraries come with DuckDB, but a loadable extension does not
# get their symbols.
include_directories(
  duckdb/third_party/snappy duckdb/third_party/lz4 duckdb/third_party/miniz
  duckdb/third_party/zstd/include duckdb/third_party/brotli/include)
set(BROTLI_DIR duckdb/third_party/brotli)

set(EXTENSION_SOURCES
    src/duckroom_extension.cpp
    src/read_exif.cpp
    src/exif_parser.cpp
    src/tiff_reader.cpp
    src/xmp_reader.cpp
    src/c2pa_reader.cpp
    src/heif_reader.cpp
    src/metadata_columns.cpp
    src/image_metadata.cpp
    src/parquet_pages.cpp
    src/read_varint.cpp
    src/read_parquet_image.cpp
    src/parquet_image_locations.cpp
    src/page_codec.cpp
    duckdb/third_party/snappy/snappy.cc
    duckdb/third_party/snappy/snappy-sinksource.cc
    duckdb/third_party/lz4/lz4.cpp
    ${BROTLI_DIR}/common/constants.cpp
    ${BROTLI_DIR}/common/context.cpp
    ${BROTLI_DIR}/common/dictionary.cpp
    ${BROTLI_DIR}/common/platform.cpp
    ${BROTLI_DIR}/common/shared_dictionary.cpp
    ${BROTLI_DIR}/common/transform.cpp
    ${BROTLI_DIR}/dec/bit_reader.cpp
    ${BROTLI_DIR}/dec/decode.cpp
    ${BROTLI_DIR}/dec/huffman.cpp
    ${BROTLI_DIR}/dec/state.cpp)

build_static_extension(${TARGET_NAME} ${EXTENSION_SOURCES})
build_loadable_extension(${TARGET_NAME} " " ${EXTENSION_SOURCES})
# As the parquet extension does; DuckDB itself already holds these for a static
# build.
target_link_libraries(${LOADABLE_EXTENSION_NAME} duckdb_zstd duckdb_miniz)

install(
  TARGETS ${EXTENSION_NAME}
  EXPORT "${DUCKDB_EXPORT_SET}"
  LIBRARY DESTINATION "${INSTALL_LIB_DIR}"
  ARCHIVE DESTINATION "${INSTALL_LIB_DIR}")
