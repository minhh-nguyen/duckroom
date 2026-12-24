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
# Snappy comes with DuckDB, but a loadable extension does not get its symbols.
include_directories(duckdb/third_party/snappy)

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
    duckdb/third_party/snappy/snappy.cc
    duckdb/third_party/snappy/snappy-sinksource.cc)

build_static_extension(${TARGET_NAME} ${EXTENSION_SOURCES})
build_loadable_extension(${TARGET_NAME} " " ${EXTENSION_SOURCES})

install(
  TARGETS ${EXTENSION_NAME}
  EXPORT "${DUCKDB_EXPORT_SET}"
  LIBRARY DESTINATION "${INSTALL_LIB_DIR}"
  ARCHIVE DESTINATION "${INSTALL_LIB_DIR}")
