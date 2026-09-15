# Product context and oracle diagnostics

## Implemented first increment

Extraction JSON now includes `layouts`, `layout_fingerprint`, `pdf_sha256`, and
`product_contexts`. Values retain `slot_id`, `source_cell_ids`, and an optional
`product_context_id`; existing product strings remain display labels. Old JSON
still loads, but it does not acquire geometry retroactively.

A layout retains original cells, half-open row/column spans, available bounding
boxes, and coordinate origins. Row and column indexes are **zero-based**, including
label/unit columns. Docling table indexes are document-wide. For example,
`page11:ocr0:column8` denotes the seventh numeric product column of the specialized
OCR layout, whose first two columns are the indicator and unit. Always inspect the
stored slots instead of inferring their IDs from a printed column number.

Slots are stable within a frozen layout artifact; rerunning another parser or
version can change them. The fingerprint covers the stored layout text and geometry.
Docling coordinates retain the supplied origin. OCR coordinates are converted from
render scale 2 into PDF points, with a top-left origin.

Direct values reference their original source cells. Reconstructed rows retain all
contributing row-cell IDs and receive a physical slot only when a unique module
column can be identified. Their provenance does not claim a unique source token.

Context typing excludes known lifecycle-stage headings, generic section titles,
Italian plant-only headings, and unnamed product-column placeholders from product
selection. A shared spanning product header can identify several module columns;
equal names in unrelated physical contexts stay distinct. A page-level product
heading supplies a page-scoped identity. Continuation across pages is not yet inferred.

Both deterministic and LLM selections require product identity evidence from the
record name or reference-product name. Plant/filename evidence alone is insufficient.
Conflicting dimension signatures cannot be overridden by the LLM. Candidates and
abstentions remain visible in comparison artifacts. These are conservative rules,
not a calibrated product-name classifier.

Legacy labels without IDs are scoped by page/table during comparison. This can
increase abstentions for old runs with repeated names. Re-extract into a **new run**
for experiments with the new context representation; do not overwrite the baseline.

## Oracle replay

The benchmark command `oracle-replay` applies manually supplied identities to
**existing values** and replays comparison without PDF conversion, network calls,
or an LLM. It cannot reconstruct missing numbers or fix module/value association.
It processes only records whose PDFs are listed in the map. Compare its results
against the same subset of the automated run.

First produce a fresh automated run so its extraction files contain layout provenance:

```bash
epd-benchmark evaluate --workspace epditaly-offset-300-n100 \
  --run-id context-v1 --ocr auto --product-adjudicator none
```

Inspect a record's `extraction.json` for its `pdf_sha256`, `layout_fingerprint`,
`layouts[].slots`, and the slot IDs of its values. Create a JSON map like this,
replacing the placeholders with the actual hashes and inspected IDs:

```json
{
  "mode": "oracle_header_map",
  "documents": [{
    "pdf_sha256": "<64-character PDF SHA-256>",
    "layout_fingerprint": "<64-character layout SHA-256>",
    "headers": [{
      "product_id": "next-binder",
      "product_label": "NEXT BINDER SL05 HI",
      "slot_id": "page11:ocr0:column8"
    }, {
      "product_id": "next-binder",
      "product_label": "NEXT BINDER SL05 HI",
      "slot_id": "page12:ocr0:column8"
    }]
  }]
}
```

Reusing `product_id` explicitly links the same product across positions or pages.
For a manually verified single-product page, use `"page_no": 20` in place of
`slot_id`. A page target assigns every extracted value on that page, so it is
inappropriate for a multi-product page. Targets must not overlap. Only map slots
containing extracted values. Numeric override fields are rejected.

```bash
epd-benchmark oracle-replay \
  epditaly-offset-300-n100/runs/context-v1 \
  --header-map header-map.json \
  --output-dir epditaly-offset-300-n100/runs/context-v1-oracle
```

The output directory must be new. Replay validates all overrides before writing
output and leaves the automated run unchanged. It saves the map, source-run/map
hashes, modified extraction copies, comparisons, and reports. Run, record, summary,
and CSV artifacts identify `oracle_header_map`; HTML and Markdown visibly mark the
result as an oracle diagnostic. Reporting rejects mixed automated/oracle records.
Automated evaluation rejects oracle caches and oracle run directories.

The oracle changes product identity only. Normal product alignment still runs on
those identities; ambiguous record names can still cause abstention. Numeric values,
raw text, modules, statuses, tolerances, and the current comparison policy remain
unchanged. These scores diagnose context limitations; they are not automated accuracy.

## Next increments

Automatic recovery of rotated/multiline headers, supported continuation propagation,
structural validation, and replacement of demonstrably wrong value associations are
separate implementation steps. The geometry and context artifacts added here provide
their input and make the oracle diagnostic possible.
