# Test images for software, C2PA, source type and PNG metadata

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

The two C2PA JPEG files are kept byte for byte as published; `png_c2pa.png` reuses the manifest
of one of them. Their signatures are not checked by
`read_exif`; the files only show that the manifest is found and read.
