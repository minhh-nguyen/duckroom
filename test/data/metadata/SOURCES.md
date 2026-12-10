# Test images for software, C2PA and source type

| File                   | Source                                                                                                            | What it holds                                                                                        |
| ---------------------- | ----------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `c2pa_created.jpg`     | `sdk/tests/fixtures/C.jpg` from [contentauth/c2pa-rs](https://github.com/contentauth/c2pa-rs) (MIT or Apache-2.0) | a C2PA manifest whose `c2pa.created` action has digital source type `algorithmicMedia`               |
| `c2pa_edited.jpg`      | `sdk/tests/fixtures/CA.jpg` from the same repository                                                              | a C2PA manifest with an ingredient (an edited image), split over two APP11 segments (~117 KB)        |
| `ai_xmp_attribute.jpg` | made for this project                                                                                             | XMP `Iptc4xmpExt:DigitalSourceType="…/trainedAlgorithmicMedia"`, EXIF Software `Image Generator 1.0` |
| `ai_xmp_element.jpg`   | made for this project                                                                                             | XMP `<Iptc4xmpExt:DigitalSourceType>…/compositeWithTrainedAlgorithmicMedia<…>`                       |
| `late_exif.jpg`        | made for this project                                                                                             | two 60,000-byte APP2 segments before the EXIF segment, so Model `Late Header Cam` starts past 64 KB  |

The C2PA files are kept byte for byte as published. Their signatures are not checked by
`read_exif`; the files only show that the manifest is found and read.
