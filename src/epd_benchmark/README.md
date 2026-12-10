# EPD extraction benchmark

`epd_benchmark` is the evaluation layer for the repository's PDF extractor. It builds a
reproducible sample of official, machine-readable EPD records and their linked PDFs, runs
`epd_extractor` on those PDFs, aligns the two representations, and reports explainable
cell-level differences. It is deliberately separate from extraction: digital database values
are ground truth for evaluation only and are never used to fill or modify PDF results.

## Workflow at a glance

```mermaid
flowchart TD
    A[epd-benchmark command] --> B{Command}
    B -->|fetch| C[List official records]
    B -->|run| C
    C --> D[Fetch digital dataset and official PDF]
    D --> E[Cache artifacts, hash PDF, write manifest]
    E -->|run| F[Evaluate ready manifest entries]
    B -->|evaluate| F
    B -->|report| G[Load existing run.json]
    F --> H[Normalize digital record to expected cells]
    F --> I[Run or reuse epd-extractor JSON]
    H --> J[Align product contexts]
    I --> K[Flatten extracted values with provenance]
    K --> J
    J --> L[Reconcile module aggregates]
    L --> M[Compare indicator/module/scenario cells]
    M --> N[Record evaluation and cell diffs]
    N --> O[Generate JSON, CSV, Markdown, and HTML reports]
    G --> O
```

## End-to-end workflow

1. **Select a source and sample.** The CLI currently exposes the official EPD Italy soda4LCA
   source through `EpdItalyAdapter`. The adapter lists records from the allowlisted public endpoint
   using `--limit` and `--start-index`. `run` performs all stages; `fetch`, `evaluate`, and `report`
   expose them separately.

2. **Acquire reproducible artifacts.** For each listed record, the adapter retrieves the complete
   digital JSON dataset, builds canonical `SourceRecord` metadata, discovers the official PDF URL,
   and downloads the PDF. Dataset files are stored under `raw/<source>/<record-id>/`, PDFs are
   cached under a hash of its official URL in `pdf-cache/`, and each PDF receives a content
   SHA-256 hash. `fetch_benchmark` writes
   `manifest.json` containing source metadata, URLs, local paths, versions, timestamps, attribution,
   and a status (`ready`, `missing_pdf`, or `download_failed`). Existing artifacts are reused unless
   `--force-download` is specified. Source downloads stay local and are excluded from Git.

3. **Normalize the digital record.** During evaluation, the source adapter converts LCIA results and
   common exchange/resource/waste/output flows into canonical `ExpectedValue` cells. Indicator UUIDs
   are resolved through the same ILCD+EPD catalog used by the extractor, with label matching as a
   fallback. Modules and scenarios are normalized, units are retained, decimal values use
   `Decimal`, and ILCD missing statuses remain explicit. Values for undeclared modules are excluded,
   while explicit zeros for declared modules are retained. Conflicts keep the first value and emit
   a warning. The normalized cells are saved as `expected.json`.

4. **Run or reuse PDF extraction.** Each ready manifest entry is passed to `extract_epd`, using the
   source-declared profile by default or the profile selected with `--profile`. OCR and extraction
   options are forwarded to the extractor. Results are cached per run and PDF hash, then copied to
   the record directory as `extraction.json`; `--force-extraction` invalidates that cache. Entries
   without usable expected data or PDF results receive `normalization_failed` or `extraction_failed`
   and do not proceed to cell comparison.

5. **Align products and flatten PDF values.** `flatten_extraction` turns every extracted module value
   into an `ExtractedCell` while retaining page, table, orientation, confidence, unit, scenario, and
   product provenance. If a PDF contains multiple product contexts, `_align_product` creates stable
   value-free context IDs and ranks them against all available record identity metadata using
   normalized text, character similarity, token overlap, variant dimensions, and the linked PDF
   filename. Scores, margins, evidence, and page/table provenance are persisted. Only a unique
   sufficiently strong match is selected; ties or weak matches produce `alignment_failed`.
   Contexts are built per result page from headings, section labels, and normalized alphanumeric
   variant codes. A single detected label must still agree with record identity, and selected
   contexts exclude both unlabeled and other-product cells. Repeated keys with no usable context
   fail alignment rather than generating cross-product numeric mismatches.
   Numeric closeness is never used to choose a product. `--product-adjudicator ollama` optionally
   sends only these identity candidates to a local cached LLM adjudicator after deterministic
   abstention.

6. **Reconcile module granularity.** If one side publishes an aggregate such as `A1-A3` and the
   other publishes its components (`A1`, `A2`, `A3`), compatible numeric component cells are summed
   and compared once at the aggregate level. Component rows are marked
   `represented_by_aggregate` and excluded from the accuracy denominator. Aggregation requires
   compatible units, scenarios, products, and value statuses.

7. **Compare cells.** `compare_extraction` matches expected and extracted cells by canonical
   indicator code, lifecycle module, and scenario. Units and ILCD statuses are checked before numeric
   comparison. Numeric values use decimal arithmetic and are accepted when the error is within:

   ```text
   max(absolute tolerance,
       relative tolerance * |digital value|,
       half the displayed precision of the PDF value)
   ```

   Relative tolerance is a fraction (`0.001` means `0.1%`). HTML diff and review tables display the
   corresponding percentage error; for a zero digital value it is undefined.

   The result distinguishes exact and tolerance matches, status/unit/numeric mismatches, missing
   extractions, indicators not published in the PDF, unexpected PDF-only cells, aggregate coverage,
   and rounding ambiguity. Numeric mismatches are retained as PDF/database inconsistencies rather
   than extraction errors; possible cross-indicator permutations are annotated but never remapped.
   Reports show pipeline cell success separately from PDF/database agreement. Duplicate PDF
   candidates are resolved by unit, status, confidence, and
   stable document order; if several remain, the diff records `alignment_ambiguous`.

8. **Persist evaluations and reports.** Each record produces a `RecordEvaluation` with status,
   counts, warnings, provenance, and `CellDiff` rows. A run-level `EvaluationRun` captures the
   manifest, extractor version, profile/OCR modes, tolerance configuration, and all records. The
   reporting stage writes aggregate `summary.json`, a flat `diffs.csv`, Markdown, and a filterable
   HTML report with a browser-based human-review workspace. Review annotations are kept separately
   in browser `localStorage` and can be exported as JSON or CSV.

## Comparison data model

- `SourceRecord`: canonical digital-record identity, version, profile, owner, URLs, and attribution.
- `ExpectedValue`: one normalized database indicator/module/scenario value.
- `ExtractedCell`: one flattened PDF value with location, orientation, confidence, and raw text.
- `CellDiff`: the explainable comparison outcome for an expected or PDF-only cell.
- `RecordEvaluation`: one record's status and all diffs.
- `EvaluationRun`: reproducibility metadata and the collection of record evaluations.

## Running the benchmark

Install the repository in editable mode:

```powershell
python -m pip install -e .
```

Run the complete workflow on a small sample:

```powershell
epd-benchmark run `
  --source epditaly `
  --limit 10 `
  --workspace benchmark-data `
  --relative-tolerance 0.001 `
  --absolute-tolerance 0.000001 `
  --ocr auto
```

Run the stages independently when iterating:

```powershell
epd-benchmark fetch --source epditaly --limit 500 --workspace benchmark-data
epd-benchmark evaluate --workspace benchmark-data --run-id epditaly-500-v1 --workers 2
epd-benchmark report benchmark-data/runs/epditaly-500-v1
```

Important options are `--workers` (default `1`, because Docling is memory intensive),
`--profile source|auto|...`, `--ocr auto|on|off`, `--force-download`, `--force-extraction`,
`--absolute-tolerance`, `--relative-tolerance`, `--no-rounding-tolerance`, and the optional
`--product-adjudicator ollama --product-adjudicator-model <model>` value-free fallback.

## Run artifacts

For controlled component comparisons, see the [modular experiment guide](../../docs/evaluation/MODULAR_EXPERIMENTS.md)
and its [example configuration](../../docs/evaluation/ablation.example.json). The `experiment`
command runs named conditions on one manifest, isolates caches, freezes inputs, and supports
resuming an interrupted matrix.

```text
benchmark-data/
  manifest.json
  raw/<source>/<record-id>/dataset.json
  pdf-cache/<url-hash>.pdf
  runs/<run-id>/
    run.json
    run-config.json
    extractions/<pdf-sha256>-<settings-hash>.json
    records/<record-id>/
      expected.json
      extraction.json
      comparison.json
    reports/
      summary.json
      diffs.csv
      report.md
      report.html
      records/<record-id>.html
```

## Source and safety boundaries

The adapter uses only the official read-only EPD Italy endpoint and official PDF links exposed by
those records. Requests are restricted to allowlisted hosts, downloads are size/signature checked,
and source terms and attribution are retained in the manifest. Review the source's document-use
terms before acquiring data and do not redistribute cached artifacts without permission.

Adding another source means implementing `BenchmarkSource` in
`src/epd_benchmark/adapters/base.py`: listing records, fetching complete datasets, building
`SourceRecord`, normalizing `ExpectedValue` cells, and downloading official PDFs. Keep acquisition,
normalization, comparison, and reporting in this package; do not make the extractor depend on
benchmark ground truth.

## Code map

- `cli.py`: `fetch`, `evaluate`, `report`, `experiment`, and combined `run` commands.
- `experiments.py`: configurable paired matrices and external normalized-output import.
- `reproducibility.py`: input/source/runtime hashes and immutable configuration stamps.
- `ingest.py`: source acquisition, caching, hashing, and manifest creation.
- `adapters/`: source-specific API, PDF, metadata, and ground-truth normalization logic.
- `runner.py`: per-entry orchestration, extraction caching, parallel evaluation, and run metadata.
- `comparison.py`: flattening, product alignment, aggregate reconciliation, tolerance-aware cell
  comparison, and mismatch classification.
- `reporting.py`: aggregate statistics, CSV/Markdown output, HTML diffs, and review UI.
- `models.py`: Pydantic contracts for manifests, expected/extracted cells, diffs, and runs.

See the repository-level [benchmarking guide](../../docs/BENCHMARKING.md) for legal-use notes,
tolerance interpretation, anomaly analysis, and experiment guidance.
