# AI labels and Content Credentials

Two standards let a file say where it came from. `read_exif` reads both:

- **C2PA** ("Content Credentials"): a signed manifest that cameras, editors and AI image generators
  can embed (JPEG: APP11 segments; PNG: a `caBX` chunk; HEIC: a `uuid` box).
- **IPTC digital source type**: a short value such as `digitalCapture` or `trainedAlgorithmicMedia`
  (made by an AI model), in the C2PA manifest or in XMP. The C2PA value wins when both are there.

```sql
SELECT filename, software, has_c2pa, source_type, generator
FROM read_exif('test/data/metadata/*.jpg') WHERE has_c2pa OR source_type IS NOT NULL
ORDER BY filename;
```

```
┌─────────────────────────────────────────┬─────────────────────┬──────────┬──────────────────────────────────────┬──────────────────┐
│                filename                 │      software       │ has_c2pa │             source_type              │    generator     │
│                 varchar                 │       varchar       │ boolean  │               varchar                │     varchar      │
├─────────────────────────────────────────┼─────────────────────┼──────────┼──────────────────────────────────────┼──────────────────┤
│ test/data/metadata/ai_xmp_attribute.jpg │ Image Generator 1.0 │ false    │ trainedAlgorithmicMedia              │ NULL             │
│ test/data/metadata/ai_xmp_element.jpg   │ NULL                │ false    │ compositeWithTrainedAlgorithmicMedia │ NULL             │
│ test/data/metadata/c2pa_created.jpg     │ NULL                │ true     │ algorithmicMedia                     │ make_test_images │
│ test/data/metadata/c2pa_edited.jpg      │ NULL                │ true     │ NULL                                 │ make_test_images │
└─────────────────────────────────────────┴─────────────────────┴──────────┴──────────────────────────────────────┴──────────────────┘
```

`generator` is the first `name` in the manifest's `claim_generator_info`, or, in older manifests,
the `claim_generator` text (which also lists versions). `test/data/e.jpeg` was made with Google's
generative AI: it has `has_c2pa = true`, `source_type = trainedAlgorithmicMedia` and `generator =
Google C2PA Core Generator Library`. Its manifest also notes a SynthID watermark; the watermark is
hidden in the pixels, and `read_exif` sees only that note.

Match the end of `source_type` and ignore case, because one IPTC value is
`compositeWithTrainedAlgorithmicMedia`:

```sql
SELECT generator, count(*) AS n FROM read_exif('~/Downloads/**/*') WHERE has_c2pa GROUP BY generator;
```

> [!IMPORTANT]
> These columns report what the file **says** about itself. They are labels, not detection.
>
> - The C2PA **signature is not checked**: a manifest could be forged or belong to another file.
>   `has_c2pa = true` means a manifest is there, not that it is valid. To verify a file, use
>   [`c2patool`](https://opensource.contentauthenticity.org/docs/c2patool/).
> - A missing label proves nothing: metadata is easy to remove, and most images carry none.
> - `source_type` and `generator` are found by looking for their fields in the manifest, not by
>   decoding all of it. A value split across two APP11 segments is missed.
> - `generator` is the tool that **wrote the manifest**, often a signing library, not necessarily
>   the model or app that made the picture.
