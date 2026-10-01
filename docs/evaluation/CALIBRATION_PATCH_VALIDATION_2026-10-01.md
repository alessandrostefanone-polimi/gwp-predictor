# Calibration patch validation - 2026-10-01

Run: `calibration-improvements-v3`. Six PDFs, 13 records. Profile `auto`, OCR `auto`, local product adjudicator `qwen3.5:4b`. Earlier runs are unchanged.

## Results

All 13 records reached comparison; no extraction failures or product-alignment failures remain in this calibration run (previously 10/13 evaluated). This does not mean every cell was extracted correctly.

| PDF | Evaluated records | Missing extraction cells | Publication unknown | Unverified numeric differences |
|---|---:|---:|---:|---:|
| C01 | 2/2 | 0 | 128 | 0 |
| C02 | 1/1 | 184 | 16 | 5 |
| C03 | 4/4 | 0 | 256 | 0 |
| C04 | 1/1 | 8 | 0 | 20 |
| C05 | 3/3 | 0 | 18 | 0 |
| C06 | 2/2 | 0 | 12 | 0 |

## Verified improvements

- PC Strand captions now identify the product; repeated headings link pages 18 and 21.
- Both cement PDFs now select the A2 catalog after OCR. Rotated names retain family, grade, and suffix; all product identities link pages 11 and 12.
- ECOPORT impact and continuation tables link pages 19 and 20. Missing cells fell from 104 to 8; the remaining missing indicator is FW.
- Barletta CALINTO SM: original OCR `063` is preserved; two pixel rereads at scales 3 and 4 returned `0,93`, producing numeric value 0.93 without using database values.
- Reports distinguish unknown publication from explicit absence. Numeric differences are unverified and no longer count as pipeline successes. Extraction and source-agreement judgments are independent in the review interface.
- Adjudication outcomes: 12 deterministic decisions (`not_needed`) and one LLM selection for ECOPORT. The selected identity matches the requested product; the final resumed comparison reused its cached decision. One adjudicated case cannot establish model performance.

## Remaining review work

There are 192 missing-extraction cells (184 PC Strand, 8 ECOPORT), 430 cells with unknown publication, and 25 unverified numeric differences (5 PC Strand, 20 ECOPORT). Another 25 cement cells are rounding-ambiguous and excluded under the existing tolerance policy. The six-document set is a development calibration set, not a final independent test set.

The two additional ECOPORT differences concern HTP-c and HTP-nc. Visual inspection of page 20 confirms the extracted PDF numbers; the database assigns the opposite values to those indicators. This confirms a difference between the supplied sources, not which source is authoritative. Review product scope and revisions before attributing responsibility.

The automated agreement is 1785/2432 (73.40%). This is not verified extraction accuracy. Comparing it directly with earlier percentages would be misleading because unknown publication now remains in the denominator.

## Validation and execution notes

- 117 automated tests passed; the optional slow PDF fixture test was excluded because these six real PDFs were processed separately.
- Report JavaScript syntax and independent source/extraction metric calculations checked with Node.
- Dependency lock check passed; changed Python files parse with Python 3.10 grammar.
- Changed-file lint checks (E4/E7/E9/F/I/B013) and Git whitespace checks passed.
- The first validation process exited with code 1 after four PDFs without a Python traceback. Resuming the same run reused its saved extractions and completed the last two PDFs with exit code 0. The cause of the first exit is unconfirmed; uninterrupted six-PDF execution is therefore not established by this validation.

Local report: `benchmark-data/samples/calibration-six-20260930/runs/calibration-improvements-v3/reports/report.html`.
