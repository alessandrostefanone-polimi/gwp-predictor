# Extraction pipeline

## Overview

The pipeline converts a PDF into a Docling document, finds ILCD+EPD indicators in every
structured table, extracts module values, and serializes them to a stable Pydantic model. It is
deterministic and does not use an LLM.

```text
PDF path
  -> Docling conversion
  -> per-page Markdown + raw table cells
  -> EN 15804 profile selection
  -> indicator label matching
  -> row- and column-oriented extraction
  -> page-text fallback for uncovered pages
  -> document-local quality assessment
  -> targeted OCR for empty or incomplete impact profiles
  -> deduplication and JSON output
```

## Package responsibilities

- `docling_adapter.py`: input validation and Docling configuration.
- `indicators.py`: catalog loading and canonical label mapping.
- `normalization.py`: OCR text, module, unit, number, and status normalization.
- `table_extractor.py`: both table orientations plus scenarios and raw header groups.
- `text_fallback.py`: flattened `Parameter / Unit / module` blocks.
- `quality.py`: document-local completeness checks and fallback routing diagnostics.
- `fallbacks.py`: the document-only contract used by targeted OCR and future model fallbacks.
- `pipeline.py`: orchestration, profile detection, fallback merging, and debug artifacts.
- `cli.py`: the `epd-extract` command.

## Catalogs and profiles

Catalog data is packaged in `src/epd_extractor/data`. Common resource, waste, and output-flow
indicators are combined with one impact profile: `en15804-a1`, `en15804-a2-ef30`, or
`en15804-a2-ef31`. Canonical code, name, UUID, version, unit, and unit-group UUID are retained.
PDF aliases are separate so tolerant matching never changes the authoritative catalog.

Auto detection distinguishes A1 from A2 through signatures such as `GWP` versus `GWP-total`,
`GWP-fossil`, and `EP-marine`. A PDF usually lacks method UUIDs, so it cannot reliably distinguish
EF 3.0 from EF 3.1. Auto selects EF 3.0 for A2 and emits a warning; use `--profile` when known.
Auto detection runs again after targeted OCR. Insufficient or conflicting evidence leaves the
profile unresolved and withholds profile-dependent impact mappings.

## Table extraction

Every matched indicator cell is evaluated in two orientations:

1. **Row orientation:** the indicator and unit are in a body row; modules are column headers.
2. **Column orientation:** indicators and units are headers; modules run down rows.

Candidates require module-labelled values. Column candidates also require a compatible unit,
which rejects percentage contribution tables. The candidate with the strongest module coverage
and unit evidence is retained. Merged scenario headings are attached to subsequent `C1-C4` and
`D` values so repeated modules remain distinct.

## Values and output

Decimal commas, scientific notation, and Unicode minus signs are normalized. `MND`, `MNR`,
`INA`, `AGG`, and missing values are preserved as statuses. Each value retains `raw_value`. Suspicious targeted-OCR values receive two pixel rereads at
different resolutions; `ocr_verification` retains the original text, scores, alternatives, and
verified/corrected/uncertain decision. The database is never consulted to correct a PDF number.

The top-level `DocumentExtraction` contains source/profile metadata, results, unmatched labels,
quality diagnostics, and warnings. Catalog names are normalized with and without their conventional
trailing acronym. A high-confidence unmatched label may be recovered in a document-local second
pass only when its catalog candidate is unique by a safe score margin; all other suggestions remain
non-authoritative. Diagnostics state which fallbacks ran, why they ran, and how many new result
occurrences they contributed. Each result contains canonical indicator
metadata, page/table provenance, orientation, confidence, and module values:

```json
{
  "indicator": {
    "code": "GWP-total",
    "uuid": "6a37f984-a4b3-458a-a20a-64418c145fa2",
    "unit": "kg CO2 eqv.",
    "profile": "en15804-a2-ef30"
  },
  "raw_label": "GWP- total",
  "page_no": 7,
  "orientation": "column",
  "values": [
    {"module": "A1", "value": 195.0, "status": "value"},
    {"module": "C1", "scenario": "100% Recycling Scenario", "value": 2.15}
  ]
}
```

The `group` field preserves raw multi-column grouping without claiming it is a product name.

## Fallback and limitations

Structured tables are preferred. The text fallback evaluates every page, so it can recover a
flattened table even when another structured table was found on the same page. A fallback
occurrence that has the same indicator, page, modules, scenarios, values, and statuses as a
structured occurrence is discarded; remaining fallback records have lower confidence.

With `ocr=auto`, safe catalog-alias recovery first re-reads structured tables containing unresolved
labels, including resource, waste, output-flow, and impact indicators. Targeted split-table OCR runs
only when structured and page-text extraction are both empty. This parser assumes a horizontally
split multi-product layout and must not be used as a general partial-result repair. Remaining
incomplete profiles and likely OCR-corrupted labels are retained in diagnostics. Fallback values
are merged only when they add a previously uncovered indicator/module/scenario/product key; a
fallback cannot replace an existing deterministic cell. `--debug-dir` exports page Markdown and
the final JSON.

The targeted OCR parser uses RapidOCR with ONNX Runtime, which is installed as a project
dependency. RapidOCR resolves and caches the matching detection, classification, and
recognition models; the parser does not require manually installed Torch model files.

All extraction fallbacks are document-only. Their request contract contains the local PDF, Docling
page Markdown, the local indicator catalog, current document-derived results, unmatched labels,
and missing catalog codes. Online EPD records and expected benchmark values are not available to
this layer. Database acquisition, normalization, and comparison remain confined to
`epd_benchmark` after extraction has completed.

Current limitations:

- Product contexts are preserved for the benchmark alignment layer; extraction itself does not use
  database identity or values to select one.
- EF 3.0 versus EF 3.1 requires an explicit profile when method UUIDs are absent.
- Non-canonical combined indicators such as `EE` are not silently mapped to `EEE` or `EET`.
- `ocr=auto` favors the PDF text layer; use `--ocr on` for scans.
- The fallback rejects uncertain layouts rather than guessing associations.

## Evaluation pipeline

`epd_benchmark` is deliberately separate from extraction so database normalization cannot alter
PDF results. It acquires official JSON/PDF pairs into a hashed local cache, normalizes digital
values to the extractor's indicator catalog, performs tolerance-aware cell comparisons, and emits
machine-readable results plus filterable HTML diffs. The complete workflow and interpretation
guidance are documented in [BENCHMARKING.md](BENCHMARKING.md).
