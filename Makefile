PROJ_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))

# Configuration of extension
EXT_NAME=waddle
EXT_CONFIG=${PROJ_DIR}extension_config.cmake

# Keep the test runner's temporary files ({TEST_DIR}) outside the repository.
# Override with: DUCKDB_TEST_TEMP_DIR_ROOT=<dir> make test
export DUCKDB_TEST_TEMP_DIR_ROOT ?= /tmp/duckroom-unittest

# Include the Makefile from extension-ci-tools
include extension-ci-tools/makefiles/duckdb_extension.Makefile