# Test images for brand, dates, location, camera settings, XMP fields, size, software, C2PA, source type and PNG metadata

| File                   | Source                                                                                                            | What it holds                                                                                        |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `c2pa_created.jpg`     | `sdk/tests/fixtures/C.jpg` from [contentauth/c2pa-rs](https://github.com/contentauth/c2pa-rs) (MIT or Apache-2.0) | a C2PA manifest whose `c2pa.created` action has digital source type `algorithmicMedia`               |
| `c2pa_edited.jpg`      | `sdk/tests/fixtures/CA.jpg` from the same repository                                                              | a C2PA manifest with an ingredient (an edited image), split over two APP11 segments (~117 KB)        |
| `ai_xmp_attribute.jpg` | made for this project                                                                                             | XMP `Iptc4xmpExt:DigitalSourceType="…/trainedAlgorithmicMedia"`, EXIF Software `Image Generator 1.0` |
| `ai_xmp_element.jpg`   | made for this project                                                                                             | XMP `<Iptc4xmpExt:DigitalSourceType>…/compositeWithTrainedAlgorithmicMedia<…>`                       |
| `late_exif.jpg`        | made for this project                                                                                             | two 60,000-byte APP2 segments before the EXIF segment, so Model `Late Header Cam` starts past 64 KB  |
| `png_exif.png` | made for this project | `eXIf` chunk with a bare TIFF block: Model `PNG Cam`, Software `PNG Tool 1.0` |
| `png_xmp.png` | made for this project | `eXIf` with the `Exif\0\0` prefix (Model `Prefixed Cam`), and an `iTXt` XMP chunk with `trainedAlgorithmicMedia` |
| `png_c2pa.png` | made for this project from `c2pa_created.jpg` | a `caBX` chunk holding the C2PA manifest store copied out of `c2pa_created.jpg`'s APP11 segment; its signature does not match this file |
| `png_late_exif.png` | made for this project | a 70,000-byte `tEXt` chunk before `eXIf`, so Model `Late PNG Cam` starts past 64 KB |
| `png_exif_after_idat.png` | made for this project | `eXIf` after the image data (Model `After Data Cam`), which `read_exif` does not read |
| `dates_original.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF Make `Test Brand`, DateTime `2021:03:04 05:06:07`, and in the Exif IFD DateTimeOriginal `2019:08:09 10:11:12` |
| `dates_changed_only.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF DateTime `2020:01:02 03:04:05` only |
| `dates_no_clock.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF DateTimeOriginal `0000:00:00 00:00:00`, as written by a camera whose clock is not set |
| `dates_zero_original.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF DateTimeOriginal of zeros (OffsetTimeOriginal +09:00), DateTime `2005:02:03 15:30:10` with OffsetTime +01:00; no XMP |
| `dates_digitized.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF DateTimeDigitized `2008:07:10 10:12:29` (OffsetTimeDigitized +02:00) and DateTime `2020:01:01 00:00:00`; no XMP |
| `gps_zero.jpg` | made for this project from `ai_xmp_element.jpg` | a GPS IFD with the position 0 N, 0 E; no XMP |
| `text_after_nul.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF Model and Software with bytes left over after their first 0 byte; no XMP |
| `sof_after_64k.jpg` | made for this project from `ai_xmp_element.jpg` | APP2 padding so the segments after it, and the SOF segment with the image size, start at 64 KB |
| `gps_north_east.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF Make `GPS Test` and a GPS IFD: 21° 1' 42.0" N, 105° 51' 15.6" E |
| `gps_south_west.jpg` | made for this project from `ai_xmp_element.jpg` | a GPS IFD: 22° 54' 0" S, 43° 10' 48" W |
| `gps_no_fix.jpg` | made for this project from `ai_xmp_element.jpg` | a GPS IFD whose coordinates have denominators of 0 |
| `gps_no_ref.jpg` | made for this project from `ai_xmp_element.jpg` | GPS coordinates without the N/S and E/W tags |
| `tags_camera.jpg` | made for this project from `ai_xmp_element.jpg` | little-endian EXIF: Orientation 6, LensModel, ISO 3200 (as a LONG), f/2.8, 1/250 s, 50 mm (75 mm in 35 mm terms), flash fired, capture time 2024-03-10 23:30:00 at +07:00 (and an OffsetTime -05:00 that must not be used), GPS 31° 30' N, 35° 30' E, 423.5 m below sea level |
| `tags_invalid.jpg` | made for this project from `ai_xmp_element.jpg` | EXIF values that must give `NULL`: Orientation 9, an f-number, a focal length and an altitude with denominator 0, ISO as text, Flash as a LONG, the offset +25:00 |
| `tags_offset.jpg` | made for this project from `ai_xmp_element.jpg` | only DateTime 2024-01-01 01:00:00 with OffsetTime -05:00 (and an OffsetTimeOriginal +09:00 that must not be used), a flash that did not fire |
| `tags_xmp.jpg` | made for this project from `ai_xmp_element.jpg` | XMP with dc:title (two languages, `&amp;`), two dc:creator and four dc:subject items, one empty |
| `tags_xmp.png` | made for this project from `../d.png` | the same XMP in an iTXt chunk |
| `heic_camera.heic` | made for this project: `sips` (Apple ImageIO) from `tags_camera.jpg`, with ISO written as a SHORT first | EXIF as an `Exif` item, image size in `ispe`, rotation in `irot` |
| `heic_xmp.heic` | made for this project: `sips` from `tags_xmp.jpg` | XMP as a `mime` item: title, author, keywords |
| `heic_ai.heic` | made for this project: `sips` from `ai_xmp_attribute.jpg` (which drops the EXIF Software tag) | XMP with `trainedAlgorithmicMedia` |
| `heic_gps.heic` | made for this project: `sips` from `gps_south_west.jpg` | EXIF GPS position |
| `heic_c2pa.heic` | made for this project from `heic_camera.heic` and `c2pa_created.jpg` | the C2PA manifest store in a `uuid` box after `ftyp`; its signature does not match this file |
| `heic_late_exif.heic` | made for this project | the Exif item starts past 64 KB, Model `Late HEIC Cam`, size 4032x3024 |
| `heic_meta_last.heic` | made for this project | `mdat` first, then `meta` and a small C2PA store, all past 64 KB, Model `Meta Last Cam` |
| `heic_idat.heic` | made for this project | items in `idat`, one in two extents, 4-byte item ids, the XMP of another image before that of the primary one |
| `heic_other_xmp.heic` | made for this project | only an XMP item that describes another image |

The two C2PA JPEG files are kept byte for byte as published; `png_c2pa.png` reuses the manifest
of one of them. Their signatures are not checked by
`read_exif`; the files only show that the manifest is found and read.
