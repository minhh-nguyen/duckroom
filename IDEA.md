# The idea behind this extension

## v0.1.1

**Audit and select image using exact byte position in parquet, avoud decompress the entire parquet file.**

- `ReadVarint()`: read a byte buffer (done: `read_varint(blob, offset)` and `ZigzagDecode`)
- read page header
- go through all pages of the image
- find 64KB of Snappy
- find images in page and parse into SQL
