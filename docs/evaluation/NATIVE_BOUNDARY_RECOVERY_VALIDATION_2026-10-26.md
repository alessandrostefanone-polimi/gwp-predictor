# Native boundary-row recovery validation - 2026-10-26

The new document-only recovery pass reconstructs orphan rows that Docling has classified as page
headers or merged into unrelated paragraphs. It reads native PDF character positions and creates
separate layout fragments. Header/product inheritance still requires the existing continuation
resolver's geometry and context checks. Original calibration runs remain unchanged.

## Real-document checks

A fresh full-PDF extraction of ECOPORT was compared with `calibration-table-continuation-v1`.
It recovers six previously absent FW rows on pages 8, 12, 14, 16, 18, and 20, adding 54 printed
module values. The existing FW row on page 9 is not duplicated. All previously extracted
indicator/page/module/product/raw-value/status tuples are unchanged across the entire PDF.

For record `8d69cb44-6123-4542-b05f-93e7b3cc4005`, page 20 now supplies:

| Module | Printed FW value |
|---|---:|
| A1 | 2,01E-01 |
| A2 | 7,37E-02 |
| A3 | 0,00E+00 |
| A1-A3 | 2,74E-01 |
| C1 | 8,82E-03 |
| C2 | 1,94E-05 |
| C3 | 8,28E-05 |
| C4 | 3,94E-06 |
| D | 0,00E+00 |

The row belongs to `ECOPORT 4 7CEM 0-20/A`. Its inherited header references point to page 19's
resource table; its value cell IDs and native character indices point to page 20. A rendered
page crop with the recovered character bounds was inspected against all nine printed values.

The record's eight missing FW comparison cells are resolved. Current aggregation rules represent
A1/A2/A3 through A1-A3, leaving five exact FW matches and one newly visible numeric difference:
the printed aggregate is 0.274, whereas the database components sum to 0.2747. The difference
exceeds the configured rounding/tolerance allowance and remains unverified. Existing 20 numeric
differences are preserved; no source values were modified to improve agreement. This comparison
reuses the product context selected in the prior run; no new LLM adjudication was performed.

With the latest implementation, an additional replay of cached Docling pages 19-20 confirms that
all 324 existing ECOPORT values in that slice remain unchanged and nine FW values are added.
A corresponding PC Strand pages 18-23 replay preserves all 324 values and adds no duplicates.
The original saved layout fingerprints of both documents remain reproducible.

## Automated checks and artifacts

- 156 automated tests pass; the optional slow fixture-PDF test was deselected. The full ECOPORT
  extraction and focused real-document replays above were performed separately.
- New tests cover correct recovery/provenance, unit/status handling, superscripts and wrapped
  exponents, incomplete/extra/shifted values, duplicate prevention for detected tables and page
  text, product/plant/scenario conflicts, scans/out-of-band rows, multiple orphan rows, native
  reader resource cleanup, pipeline integration without OCR, JSON round trips, and legacy hashes.
- Changed-file lint (E4/E7/E9/F/I), Python 3.10 syntax, and Git whitespace checks pass.

Local artifacts are under the Git-ignored directory:
`benchmark-data/samples/calibration-six-20260930/analysis/native-boundary-20261026/`.
They include full/focused extraction JSON, the full record comparison, `focused-summary.json`,
the visual bounds check `ecoport-fw-recovery.png`, and `reports/report.html` with cell evidence.

This is not a complete rerun of the six-document calibration set or an independent accuracy
estimate. Recovery deliberately abstains without native text, a usable preceding product/schema,
at least two result columns, or a complete unambiguous geometric alignment. Non-native scans and
headerless column-oriented tables remain outside this pass.
