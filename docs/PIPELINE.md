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
  -> deduplication and JSON output
```

## Package responsibilities

- `docling_adapter.py`: input validation and Docling configuration.
- `indicators.py`: catalog loading and canonical label mapping.
- `normalization.py`: OCR text, module, unit, number, and status normalization.
- `table_extractor.py`: both table orientations plus scenarios and raw header groups.
- `text_fallback.py`: flattened `Parameter / Unit / module` blocks.
- `pipeline.py`: orchestration, profile detection, fallback, deduplication, and debug artifacts.
- `cli.py`: the `epd-extract` command.

## Catalogs and profiles

Catalog data is packaged in `src/epd_extractor/data`. Common resource, waste, and output-flow
indicators are combined with one impact profile: `en15804-a1`, `en15804-a2-ef30`, or
`en15804-a2-ef31`. Canonical code, name, UUID, version, unit, and unit-group UUID are retained.
PDF aliases are separate so tolerant matching never changes the authoritative catalog.

Auto detection distinguishes A1 from A2 through signatures such as `GWP` versus `GWP-total`,
`GWP-fossil`, and `EP-marine`. A PDF usually lacks method UUIDs, so it cannot reliably distinguish
EF 3.0 from EF 3.1. Auto selects EF 3.0 and emits a warning; use `--profile` when known.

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
`INA`, `AGG`, and missing values are preserved as statuses. Each value retains `raw_value`.

The top-level `DocumentExtraction` contains source/profile metadata, results, unmatched labels,
and warnings. Each result contains canonical indicator metadata, page/table provenance,
orientation, confidence, and module values:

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

Structured tables are preferred. The fallback evaluates every page, so it can recover a flattened
table even when another structured table was found on the same page. A fallback occurrence that
has the same indicator, page, modules, scenarios, values, and statuses as a structured occurrence
is discarded; remaining fallback records have lower confidence. `--debug-dir` exports page
Markdown and the final JSON.

Current limitations:

- Product names are not resolved.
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
