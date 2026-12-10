# Modular extraction experiments

Use `epd-benchmark experiment` to compare extraction components on the same saved
manifest. It does not download a new sample or change existing calibration runs.

The example configuration, [ablation.example.json](ablation.example.json), defines:

| Condition | Table continuation and cross-page product linking | Native orphan-row recovery |
|---|---|---|
| `table_independent` | Disabled | Disabled |
| `continuation` | Enabled | Disabled |
| `continuation_native` | Enabled | Enabled |

These conditions share OCR, catalog/profile selection, page-text fallback, numeric
normalization, and comparison tolerances. `table_independent` means tables are
interpreted independently; it still uses structured tables and the shared parser.
Native recovery requires both continuation and `include_fallback` to be enabled.

## Run a matrix

From the repository root, inspect the plan for the existing development sample:

```powershell
python -m epd_benchmark experiment `
  --workspace benchmark-data/samples/calibration-six-20260930 `
  --config docs/evaluation/ablation.example.json `
  --experiment-id calibration-ablation-v1 `
  --dry-run
```

Remove `--dry-run` to execute. Start with the default single worker because PDF
conversion is memory intensive; `--workers 2` processes different PDFs in parallel.
Records sharing a PDF and extraction settings share one extraction cache and worker.
The same PDF with different requested profiles gets separate cache entries.

Repeat the identical command to resume after interruption. Manifest, source/data
hashes, runtime package versions, config, selected conditions, and worker count are
frozen. Changes require a new experiment ID. Existing runs without a configuration
stamp also require a new run ID. Dry runs validate the selection and input PDF hashes
and report missing external files, without creating outputs or running conversion;
execution additionally checks the frozen snapshot against any existing experiment.

For a smaller matrix, use `--conditions table_independent continuation`. This
selection is also frozen: use a different ID to run another selection. Explicit
selection can include a condition whose `enabled` field is false.

## Configure additional conditions

Copy the JSON example, give each condition a unique name, and edit its `features`:

```json
{
  "name": "without_page_text",
  "features": {
    "include_fallback": false,
    "table_continuation": true,
    "native_boundary_recovery": false
  }
}
```

`include_fallback` controls page-text extraction and native recovery eligibility;
OCR and targeted table recovery remain controlled by the shared `ocr` setting.
Use `product_adjudicator: "ollama"` and `product_adjudicator_model` on a separate
condition to study optional identity adjudication. The default is `none`. The
snapshot records the model name and endpoint, so retain the actual local model
weights separately if using an LLM in a publication experiment.

## Import an independent extractor

The disabled `independent` example condition uses `backend: "external_json"`.
Generate its outputs separately, then set `external_extractions_dir` to their folder
and enable or explicitly select that condition. Relative directories resolve against
the configuration file's directory.

Each unique ready PDF requires `<pdf-sha256>.json`, a JSON serialization of
`epd_extractor.models.DocumentExtraction`, with `evaluation_mode: "automated"` and
`pdf_sha256` equal to the source PDF's actual hash. Preserve printed values/statuses,
units, modules, products, scenarios, and location evidence. External outputs use the
same comparison and product-alignment code as pipeline conditions. Oracle outputs
and incorrect PDF hashes are rejected; external JSON content hashes are frozen.
Missing files appear in the dry-run plan and block execution. Pipeline feature
switches cannot be supplied for an external condition.

This interface imports normalized results; it does not run an external model or
establish independence of that model's training or prompts.

## Outputs and interpretation

Under the chosen workspace:

```text
experiments/<experiment-id>/
  experiment.json       # Frozen inputs/config/source/runtime snapshot
  summary.json          # Existing benchmark summaries for each condition
  paired-records.csv    # One row per source record, metrics for each condition
  paired-pdfs.csv       # Unique-PDF summaries by condition
  report.md             # Matrix summary and links to HTML reports
runs/<experiment-id>--<condition>/
  run-config.json
  run.json
  extractions/<pdf-sha256>-<settings-hash>.json
  timings/<pdf-sha256>-<settings-hash>.json
  records/<record-id>/
  reports/report.html
```

Partial comparison files are updated after each completed condition. Failed and
abstained records remain visible. Empty diffs on failed records are not successful
comparisons. Use the unique-PDF view when several database records share a PDF;
related declaration families still need separate grouping for statistical analysis.

Timing files measure newly computed extraction, or JSON loading for external inputs.
They exclude comparison/reporting and are retained on cache reuse. External JSON
load times are not the independent model's inference times. These timings are not a
controlled runtime benchmark: operating-system/model caches and startup can differ.

The reports measure automated PDF/database agreement. They do not compute precision,
recall, F1, confidence intervals, or significance against independently annotated PDF
cells. Keep development PDFs separate from the final holdout, and add a frozen human
reference and scorer before making extraction accuracy claims for publication.
