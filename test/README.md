# Testing this extension

The `sql` directory holds the tests for duckroom, written as
[SQLLogicTests](https://duckdb.org/docs/stable/dev/sqllogictest/intro). They read the images in
`data/`; `data/metadata/SOURCES.md` says where each test image comes from.

`make test` does not build first, so build, then run the tests:

```bash
GEN=ninja make
make test
```

or, for a debug build:

```bash
make debug
make test_debug
```
