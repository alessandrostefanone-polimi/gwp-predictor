# EPD numerical data extractor

This repository contains a deterministic document-intelligence pipeline that converts an
Environmental Product Declaration (EPD) PDF into structured EN 15804 lifecycle indicator data.
It uses Docling for PDF layout analysis, maps labels to packaged ILCD+EPD catalogs, associates
each value with its lifecycle module and context, and returns a stable Pydantic/JSON document.
The extraction path does not use an LLM or external reference values.

## Workflow at a glance

```mermaid
flowchart TD
    A[Local EPD PDF] --> B[Validate input and convert with Docling]
    B --> C[Structured tables]
    B --> D[Per-page Markdown]
    D --> E[Detect EN 15804 profile]
    E --> F[Load common and profile-specific ILCD+EPD catalog]
    C --> G[Match indicators and parse row/column tables]
    D --> H[Parse flattened Parameter / Unit / Module blocks]
    F --> G
    F --> H
    G --> I[Merge and deduplicate document-derived cells]
    H --> I
    I --> J[Assess completeness and unmatched labels]
    J -->|Incomplete, safe label suggestion| K[Re-read tables with document-local aliases]
    J -->|No results and OCR auto| L[Targeted split-table OCR]
    J -->|Sufficient result| M[Finalize]
    K --> M
    L --> M
    M --> N[Canonical JSON + diagnostics + provenance]
```

## End-to-end extraction workflow

1. **Input and document conversion.** `extract_epd` accepts a local PDF through the Python API or
   `epd-extract` CLI. The input is resolved and validated, then Docling converts it into a document
   containing layout-aware tables and page content. Each page is also exported independently as
   Markdown. OCR is forced for the initial conversion only with `ocr="on"`; `auto` prefers the
   existing PDF text layer.

2. **Profile selection and catalog loading.** The concatenated page text is inspected for A1 or A2
   label signatures. In automatic mode, A2 documents use the EF 3.0 catalog and emit a warning
   because PDF labels alone cannot reliably distinguish EF 3.0 from EF 3.1. A profile can instead
   be selected explicitly. The resulting registry combines common resource, waste, and output-flow
   indicators with the chosen impact profile, preserving canonical codes, names, UUIDs, versions,
   units, and unit-group UUIDs.

3. **Primary structured-table extraction.** Every Docling table is expanded to a rectangular grid,
   including merged cells. Normalized table cells are conservatively matched against canonical
   indicator labels and known aliases. For each match, the parser evaluates both common layouts:

   - **Row-oriented:** the indicator and unit are in a row and lifecycle modules are column headers.
   - **Column-oriented:** indicators and units are headers and lifecycle modules run down rows.

   The candidate with the best module coverage and unit evidence is retained. Unit compatibility is
   required for column-oriented results, which helps reject percentage contribution tables. Merged
   headings, repeated modules, scenario labels, and explicit product/variant labels are preserved as
   `group`, `scenario`, and `product` context.

4. **Value normalization.** Values are linked to normalized EN 15804 modules such as `A1`, `A1-A3`,
   `C1`, or `D`. Decimal commas, scientific notation, Unicode minus signs, and common OCR artifacts
   are normalized. ILCD states such as `MND`, `MNR`, `INA`, `AGG`, and missing values remain explicit
   statuses rather than being coerced to numbers; the original cell is retained as `raw_value`.

5. **Page-text fallback.** When fallbacks are enabled, every page is also inspected for flattened
   vertical `Parameter / Unit / module` blocks that Docling did not retain as structured tables.
   These records receive lower confidence. Exact occurrences already recovered from tables are
   discarded, while genuinely new occurrences are kept.

6. **Document-local quality and recovery.** The pipeline records extracted and missing impact codes,
   unmatched likely labels, and low-confidence results. Fuzzy matches are normally returned only as
   non-authoritative suggestions. With `ocr="auto"`, an incomplete extraction may trigger a safe
   second table pass when the best suggestion is unambiguous and refers to a missing impact code.
   If no results exist at all, a final targeted OCR parser can inspect image-heavy, horizontally
   split result tables, infer product columns, and assign their values to `A1-A3`. This specialized
   fallback is not used as a general partial-result repair.

7. **Merge, diagnostics, and serialization.** A fallback may add only a previously uncovered
   indicator/module/scenario/product key; it cannot overwrite a deterministic cell. Results and
   unmatched labels are deduplicated, explicit page-level product context is attached where
   available from headings, section labels, and normalized variant codes. Merged numeric cells are
   split only when their token count can be reconciled unambiguously with ordered module headers;
   ambiguous scalar cells are never silently concatenated. Quality is then assessed again. The final
   `DocumentExtraction` includes profile
   metadata, canonical results, indicators mentioned by the PDF, unmatched suggestions, fallback
   diagnostics, warnings, confidence, and page/table provenance. It is serialized as JSON; an
   optional debug directory also receives per-page Markdown and the final extraction.

## Output shape

Each result represents one indicator occurrence and contains canonical catalog metadata plus its
source context and module values. A shortened example is:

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
  "table_index": 2,
  "orientation": "column",
  "source": "table",
  "confidence": 0.82,
  "values": [
    {"module": "A1", "value": 195.0, "status": "value", "raw_value": "1.95E+02"},
    {"module": "C1", "scenario": "100% Recycling Scenario", "value": 2.15}
  ]
}
```

## Running the extractor

Install the package in editable mode:

```powershell
python -m pip install -e .
```

Use the CLI:

```powershell
epd-extract dataset/docs/08.pdf --pretty
epd-extract document.pdf --output result.json
epd-extract document.pdf --profile en15804-a2-ef31 --ocr on --debug-dir debug
```

Or call the Python API:

```python
from epd_extractor import extract_epd

result = extract_epd(
    "dataset/docs/08.pdf",
    profile="en15804-a2-ef30",
    ocr="off",
)
print(result.model_dump_json(indent=2))
```

The CLI returns `0` when at least one indicator is extracted, `2` for invalid input, `3` for a
conversion/backend failure, and `4` when conversion succeeds without results. `--no-fallback`
disables the page-text pass; `--profile`, `--ocr`, and `--debug-dir` control the other main runtime
choices.

## Test on the six calibration PDFs

With the project's Python environment active, run this from the repository root in PowerShell
if you already have the `benchmark-data/samples/calibration-six-20260930` workspace locally:

```powershell
python -m epd_benchmark experiment `
  --workspace benchmark-data/samples/calibration-six-20260930 `
  --config docs/evaluation/ablation.example.json `
  --experiment-id calibration-current-v1 `
  --conditions continuation_native `
  --workers 1
```

This condition uses automatic profile detection and OCR, table continuation, native text row
recovery, and deterministic product alignment. Add `--dry-run` to check the plan first. If
interrupted, repeat the same command to resume. Use a new experiment ID when changing the
code, configuration, or sample. The experiment report is written under
`<workspace>/experiments/calibration-current-v1/report.md` and links to the HTML cell comparisons.

If the calibration workspace is unavailable, see [Benchmark setup](docs/BENCHMARKING.md) to create
a local workspace. See the [experiment guide](docs/evaluation/MODULAR_EXPERIMENTS.md) for paired
comparisons, including optional LLM adjudication. Automated comparisons measure PDF/database
agreement. For extraction accuracy, start with the independent PDF transcription described in the
[reviewer protocol](docs/FIRST_EVALUATION.md).

## Scope and repository layout

- `src/epd_extractor/` contains the production extraction pipeline.
- `src/epd_extractor/data/` contains the packaged EN 15804+A1 and A2 EF 3.0/3.1 catalogs.
- `docs/PIPELINE.md` documents detailed matching rules, fallback constraints, and limitations.
- `src/epd_benchmark/` is a separate evaluator: it obtains official digital/PDF pairs, normalizes
  the digital records, compares cells with numeric tolerances, and produces machine-readable and
  HTML reports. Benchmark values never enter the extraction pipeline.
- `src/graph.py` and `epd-agent/` contain an auxiliary LangGraph/Ollama prototype that classifies
  Docling tables, dispatches per-table LLM workers, optionally queries a compliance endpoint, and
  summarizes their findings. It is not part of the canonical `epd-extract` workflow described above.
- `notebooks/` contains exploration and experiments; `tests/` covers extraction and benchmarking.

Current limitations are deliberate: product-name resolution is heuristic, EF 3.0 versus EF 3.1
must be specified when label evidence is insufficient, non-canonical combined indicators are not
silently remapped, and uncertain layouts are rejected rather than guessed. See
[the detailed pipeline documentation](docs/PIPELINE.md) and
[benchmarking documentation](docs/BENCHMARKING.md) for the full technical notes.

## Development

```powershell
python -m pytest -q

$env:RUN_PDF_TESTS = "1"
python -m pytest -m pdf -q
```

The indicator catalogs are derived from the Apache-2.0 licensed
[InDataWG ILCD+EPD Data Format](https://github.com/InDataWG/ILCD-EPD-Data-Format).
