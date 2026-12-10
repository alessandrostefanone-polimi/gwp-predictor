# Benchmarking PDF extraction

For configurable paired ablations (table-independent parsing, continuation, native recovery, and
an imported independent baseline), see [Modular experiments](evaluation/MODULAR_EXPERIMENTS.md).

`epd-benchmark` evaluates `epd-extractor` against official machine-readable EPD data. The first
implemented source is the public EPD Italy soda4LCA node explored in
`notebooks/gwp_retrieval.ipynb`. It uses only the official read-only JSON endpoint and official
`epditaly.it` PDF links exposed by each record; it does not scrape search pages or bypass access
controls.

Review the [EPDItaly notice about document use](https://www.epditaly.it/en/2025/10/27/terms-relating-to-the-use-of-epditaly-documents/)
before using downloaded documents. Source PDFs and JSON are cached locally under
`benchmark-data/`, which is excluded from Git. Do not redistribute source artifacts unless their
licence explicitly permits it. Reports retain attribution and links to the original records.

## Quick start

Install the project in editable mode after pulling these changes:

```powershell
python -m pip install -e .
```

Run a small end-to-end experiment:

```powershell
epd-benchmark run `
  --source epditaly `
  --limit 10 `
  --workspace benchmark-data `
  --relative-tolerance 0.001 `
  --absolute-tolerance 0.000001 `
  --ocr auto
```

The default relative tolerance is `0.001` (0.1%) and the default absolute tolerance is `1e-6`.
PDF display rounding is also considered: if a table prints `1.23`, a database value that rounds
to `1.23` is accepted. Disable this rule with `--no-rounding-tolerance`.
Rounding tolerance never crosses zero: a PDF value displayed as zero is not accepted as a match
for a non-zero database value (or vice versa) merely because the non-zero value would round to zero.

For large experiments, run the resumable stages separately:

```powershell
epd-benchmark fetch --source epditaly --limit 500 --workspace benchmark-data

epd-benchmark evaluate `
  --workspace benchmark-data `
  --run-id epditaly-500-v1 `
  --relative-tolerance 0.001 `
  --workers 2

epd-benchmark report benchmark-data/runs/epditaly-500-v1
```

Docling is memory intensive. Start with one worker; increase `--workers` only when the machine has
enough RAM. Extraction JSON is cached per run and reused unless `--force-extraction` is supplied.
Downloads are cached by official PDF URL and reused unless `--force-download` is supplied.

## Acquisition and reproducibility

`fetch` creates `benchmark-data/manifest.json`, containing:

- source record ID, registration number, version, owner, and declared profile;
- digital dataset and official PDF URLs;
- local artifact paths and the PDF SHA-256;
- retrieval time, source endpoint, start index, and requested sample size;
- source attribution and document-use notice.

Only HTTPS requests to the allowlisted EPD Italy node and website hosts are accepted. Downloads
have a 100 MB limit and must start with a valid PDF signature. Requests are sequential and include
a small delay by default.

## Ground-truth normalization

The adapter normalizes both:

- `LCIAResults/LCIAResult`, containing environmental impact indicators; and
- `exchanges/exchange`, containing common energy, resource, waste, and output-flow indicators.

ILCD UUIDs are mapped to the same canonical catalogs used by `epd-extractor`. Where the digital
record supplies an explicit module declaration, database placeholder values for undeclared
modules are excluded. Explicit zero values for declared modules are retained for both LCIA results
and exchanges: a present zero is distinct from an absent value. The adapter selects A1, A2 EF 3.0,
or A2 EF 3.1 metadata from compliance and method UUIDs.

## Comparison rules

Cells are keyed by indicator, lifecycle module, scenario, and—where present—product variant.
Multi-product PDFs are represented as stable, value-free product contexts with label, page/table
provenance, and extraction confidence. Alignment ranks them against the record name, reference-flow
name, alternative product names, manufacturer/geography metadata, variant signatures, and the linked
PDF filename. Numeric proximity is never used to select a product. The selected context, candidate
scores, score margin, and evidence are persisted in `ProductAlignment`.

Result pages are segmented before comparison. Product identities may come from explicit product
terms, environmental-performance section labels, or punctuation-insensitive alphanumeric variant
codes. Generic section prefixes are removed before scoring. Once a context is selected, unlabeled
cells and cells belonging to every other context are excluded. A lone detected label is still scored
against record identity; it is not accepted merely because it is the only label. Repeated
indicator/module keys without usable contexts produce `alignment_failed` instead of numeric diffs.

If deterministic evidence is insufficient, the default behavior remains `alignment_failed`. An
optional local Ollama adjudicator can inspect the same value-free identity payload by passing
`--product-adjudicator ollama`; it must return one supplied context ID or abstain. Responses are
cached by model, prompt version, record metadata, and candidates. Non-local Ollama endpoints are
rejected. Expected or extracted environmental values are absent from this interface.

Module granularity is reconciled without inventing component values. If one source publishes
`A1-A3` and the other publishes A1, A2, and A3, the detailed side is summed and compared once as
`A1-A3`. The component cells are reported as `represented_by_aggregate` and excluded from the
accuracy denominator. Aggregation requires compatible units, scenarios, products, and numeric
statuses.

For numeric cells, the accepted
tolerance is:

```text
max(
  absolute tolerance,
  relative tolerance × |database value|,
  half of the PDF value's displayed precision
)
```

Relative tolerance is expressed as a fraction: for example, `0.001` is `0.1%`. The absolute or PDF
rounding tolerance can still be larger, especially for small database values. HTML diff and review
tables show percentage error as `|PDF − database| / |database| × 100`; it is undefined when the
database value is zero.

The evaluator uses decimal arithmetic. It separately reports exact matches, accepted tolerance
matches, numeric mismatches, missing extractions, unexpected extractions, status mismatches, and
unit mismatches. `MND`, `MNR`, `INA`, `AGG`, and missing statuses are compared without converting
them to zero. Numeric mismatches are unverified differences: they reduce automated agreement,
and require review to distinguish extraction errors from genuine source discrepancies. They are
not counted as successful extractions. Legacy JSON fields named `pipeline_cell_success_rate` and
`expected_cell_accuracy` now measure agreement only, not human-verified extraction accuracy. When a mismatched PDF value agrees with a
different database indicator for the same module, the diff is annotated as a possible indicator
permutation without changing either mapping or number.

When more than one PDF value can match the same database indicator/module, the numerically closest
candidate is not selected. After product alignment, remaining duplicate occurrences are selected by
unit, status, confidence, and stable document order; the alignment is marked ambiguous. Ambiguities
are counted separately from both extraction errors and source inconsistencies.

Merged table cells are tokenized before scalar parsing. When the ordered value-token count matches
the ordered lifecycle-module headers, the row is reconstructed and marked `alignment_repaired`.
Cells containing multiple numeric tokens are never concatenated into one number; an irreconcilable
row remains an extraction/alignment problem rather than becoming a numeric inconsistency.

With `--ocr auto`, the normal text/table path runs first. When it extracts no indicators, the
extractor scans numeric pages in the latter half of the document and applies a targeted OCR parser
for horizontally split tables containing indicator rows and multiple product columns. This avoids
the cost of full-document OCR for normal PDFs.

## Results and diff view

Each run writes:

```text
benchmark-data/runs/<run-id>/
  run.json
  records/<record-id>/
    expected.json
    extraction.json
    comparison.json
  reports/
    report.html
    report.md
    summary.json
    diffs.csv
    records/<record-id>.html
```

`report.html` contains experiment-level counts, links to a filterable record diff, and a human
review workspace. Each cell diff shows the database value, extracted value, absolute difference,
result classification, candidate count, PDF page, table, extraction orientation, and explanation.
`summary.json` and `diffs.csv` are suitable for further analysis.

### Human adjudication

The human review table includes every automated cell diff plus a record-level row for documents
that failed before cell comparison. A reviewer can label each row as a correct extraction,
extraction error, ground-truth issue, benchmark/alignment issue, not comparable, or uncertain.
A separate source-agreement judgment records agreement, confirmed discrepancy, non-comparability,
or uncertainty. A correct extraction may also expose a confirmed source discrepancy. Reviewers
can optionally assign a more specific error type and note. Filters and
bulk labeling are provided for repeated error patterns.

Annotations are kept separate from the raw benchmark and stored in browser `localStorage`, scoped
to the run ID. Export review JSON regularly as the durable, importable annotation artifact; the CSV
export is convenient for analysis. Live human-adjusted accuracy uses only reviewed expected cells
labeled `correct_extraction` or `extraction_error`. The separate source verdict does not exclude
a cell from this accuracy denominator. Legacy source-only labels remain exclusions until a reviewer
adds an extraction verdict. Ground-truth issues, benchmark issues, and non-comparable rows also
remain exclusions. JSON/CSV exports include `source_verdict`; new JSON exports use schema version 2
and retain compatibility with older annotations. Unexpected extracted cells labeled as extraction errors are reported
separately as false-positive extras.

An indicator that was not recognized is `publication_unknown`, not proof that it is absent.
Only explicit absence evidence allows `not_published` and exclusion from the denominator.
Unknown publication and uncertain numeric OCR stay visible in the expected-cell denominator.

The primary agreement denominator contains expected database cells. Unexpected PDF keys are
reported separately. Reports always show both counts and denominators, including documents that
failed conversion or ground-truth normalization.

## Interpreting anomalies

A discrepancy is not automatically an extractor defect. Common external causes include:

- a PDF version that differs from the digital dataset version;
- a database placeholder zero for an undeclared module;
- several product variants in one PDF;
- database values stored at higher precision than the published table;
- an incorrectly published digital record.

Manually audit a random sample of passes and every error category before treating aggregate results
as a definitive accuracy estimate. Use a development sample for evaluator changes and preserve a
separate frozen holdout for the final experiment.

## Adding another legal source

Implement `epd_benchmark.adapters.base.BenchmarkSource` for another official API or bulk export.
The adapter must provide listing, complete digital datasets, official PDF downloads, canonical
normalization, attribution, and terms URLs. Add a source only after confirming its licence and API
conditions; never substitute HTML scraping for a restricted API.

## Product-context diagnostics

See [modular extraction experiments](evaluation/MODULAR_EXPERIMENTS.md) for a configurable
component-ablation matrix, separate per-condition caches, frozen inputs, interruption recovery,
and an import interface for independent extractor outputs.

See [product context and oracle replay](PRODUCT_CONTEXT.md) for the geometry/context
artifacts, conservative identity checks, and the `oracle-replay` diagnostic command.


### OCR evidence and LLM diagnostics

Auto profile detection is repeated after targeted OCR. Insufficient or conflicting profile evidence
withholds profile-dependent impacts; common resource and waste indicators remain available. The
selected profile and its evidence are retained in extraction JSON. EF 3.0 versus EF 3.1 still requires
an explicit choice when the PDF supplies no distinguishing evidence.

Rotated product headers are read from their own physical columns. Incomplete strength-class labels
are ineligible for alignment. Repeated full identities can link complementary result pages; columns
are never linked solely because two tables have equal widths. Numeric OCR with low recognition
confidence or suspicious leading zeros is reread from PDF crops at two resolutions. Agreeing
high-confidence rereads can correct the value; disagreement yields `uncertain_ocr`. Original text,
recognition scores, rereads, and the decision remain in `ocr_verification` and diff CSV exports.
Recognition scores are heuristics, not calibrated probabilities of correctness.

Product alignment records an adjudication outcome even when no LLM call is needed or possible:
`not_needed`, `disabled`, `no_eligible_candidates`, `selected`, `abstained`, `timeout`,
`invalid_response`, or `request_failed`. Calls also retain model, prompt version, elapsed time, and
cache status. Failed requests are audited and can be retried. The LLM receives identity text and
provenance, not PDF pixels or environmental values. A deterministic decision therefore does not
measure LLM performance; assess its decisions separately on cases it actually adjudicates.
