# Table continuation validation - 2026-10-21

The extractor now resolves structured-table schemas before interpreting result rows. It records
header inheritance separately from product-section links and preserves physical value provenance.
Conflicting identities/scenarios, incompatible geometry, repeated indicator rows, and unresolved
result tables block continuation. Original benchmark runs were not modified.

## Focused real-document validation

Baseline: `calibration-qwen35-4b-v3`, automatic profile and OCR.

- PC Strand (`588355c9-ea48-4b9b-9f9e-e4c840fa0733`): freshly converted pages 18-23 with Docling,
  cached the conversion, then replayed the normal extraction pipeline with its default fallbacks.
  Header links connect pages 18-19 and 21-22. A separate product-section link connects pages 22-23.
  The selected PC Strand context spans all five result pages. Missing comparison cells fell from
  **184 to 0**. There are 210 agreeing comparisons, 108 detailed cells represented by aggregates,
  eight publication-unknown cells (GWP-total), and six unverified numeric differences. The additional
  numeric difference is the newly recovered ADPF A1-A3 aggregate; no discrepancy was auto-corrected.
- Calinto (`95633d36-b608-4bd8-96f4-911a754d9948`): freshly extracted the entire PDF with automatic
  OCR. Every extracted indicator/page/module/product/raw-value/status tuple across all OCR products
  equals the baseline. The CALINTO context remains linked across pages 11-12. Its comparison remains
  26 exact matches, six publication-unknown cells, and five rounding-ambiguous cells.
- ECOPORT (`8d69cb44-6123-4542-b05f-93e7b3cc4005`): freshly converted pages 19-20 and replayed the
  pipeline. Three product-section links retain the product across its separate tables. The 196
  agreeing comparisons, 108 aggregate-represented cells, and 20 numeric differences are preserved.
  Eight unresolved FW cells change from missing extraction to publication unknown because this
  focused conversion excludes the other pages' publication evidence. This is not a recovered FW row.

PC Strand pages 18, 19, 22, and 23 were rendered and visually inspected, including the wrapped
scientific exponents, the page-22 resource continuation, and the waste-table caption preceding its
page-23 values. The scalar tokenizer now accepts whitespace inside scientific exponents while
continuing to reject multiple merged numbers as a scalar.

These are focused validations, not a new complete six-PDF benchmark, independent reference
annotation, or a general extraction-accuracy estimate. PC Strand and ECOPORT reuse fresh cached
Docling conversions during extraction replay; Calinto was run from the full source PDF. No online
database values were used for header reconstruction or product assignment.

Local artifacts (source artifacts remain Git-ignored):

- `benchmark-data/samples/calibration-six-20260930/analysis/table-continuation-20261021/reports/report.html`
- The same directory contains `run.json`, `validation-summary.json`, and individual extraction and
  comparison JSON files for all three records. Review details expose inherited header cell IDs and
  table links; CSV export retains them as separate fields.

## Automated checks

- 136 tests passed; the optional slow PDF fixture test was deselected. The real-document checks
  above were performed separately. On Windows, tests were run with Python's `-X utf8` flag because
  an existing report test reads UTF-8 HTML using the process's default encoding.
- New regressions cover headerless fragments, product columns, legends, rejected geometry and
  identity/scenario/module conflicts, repeated indicators, incomplete rows, explicit-table unit
  abbreviations, JSON round trips, and evidence propagation into benchmark HTML.
- Changed-file lint checks (E4/E7/E9/F/I), Python 3.10 syntax parsing, and Git whitespace checks pass.

The first version deliberately abstains for missing geometry, distant result pages, reordered
columns, and headerless column-oriented tables. Existing explicit row/column extraction and the
targeted OCR fallback remain available. Broader layout-family coverage still requires a larger,
independently reviewed dataset.
