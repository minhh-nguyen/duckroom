PROJ_DIR := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))

# Configuration of extension
EXT_NAME=duckroom
EXT_CONFIG=${PROJ_DIR}extension_config.cmake

# Keep the test runner's temporary files ({TEST_DIR}) outside the repository.
# Override with: DUCKDB_TEST_TEMP_DIR_ROOT=<dir> make test
export DUCKDB_TEST_TEMP_DIR_ROOT ?= /tmp/duckroom-unittest

# cmake-format 0.6.13, used by format-check and format-fix, crashes on recent Python versions
# (seen with 3.15). When uv can provide Python 3.12, run the format tools on it, in their own venv
# (duckdb/.cache/prepare-venv-py312). Without uv, as on CI, the defaults are kept.
FORMAT_PYTHON := $(shell uv python find 3.12 2>/dev/null)
ifneq ($(FORMAT_PYTHON),)
format format-check format-fix: export PYTHON = $(FORMAT_PYTHON)
format format-check format-fix: export PREPARE_VENV = .cache/prepare-venv-py312
endif

# Include the Makefile from extension-ci-tools
include extension-ci-tools/makefiles/duckdb_extension.Makefile
