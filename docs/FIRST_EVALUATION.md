# First evaluation protocol — draft for the research team

Prepared 2026-09-30. Proposed scope: all supported environmental indicators, with GWP
reported separately; EPDItaly first. Sample sizes below are planning targets, to be
revised using measured annotation time and the intended precision of the estimates.
This protocol has not yet been executed or agreed by the four researchers.

## Two separate research questions

1. **PDF extraction:** How accurately and completely does the pipeline recover the
   supported information printed in an EPD PDF?
2. **Database auditing:** After verifying document identity and comparability, how
   effectively does it identify differences between the PDF and the digital record?

For question 1, the reference is independent human transcription of the PDF. For
question 2, compare that transcription against the original digital record, checking
the database normalizer separately. A difference alone does not establish which
published source is wrong. Use “confirmed PDF/database discrepancy” unless an
authoritative correction or other independent evidence establishes a database error.
Accurate transcription also does not validate the underlying life-cycle assessment.

An extraction can be correct AND reveal a source discrepancy. Keep these judgments
in separate columns; they are not mutually exclusive labels.

## What the existing repository establishes

The saved `epditaly-offset-300-n100/runs/extraction-quality-offset-300` report contains
100 records linked to 40 unique PDFs, all with source profile `en15804-a2-ef30`.
It reports 98.37% pipeline cell success, 97.59% record-weighted agreement, and
88.53% unique-PDF macro agreement. These are existing automated diagnostics, not
human-validated extraction accuracy or evidence about all EPD databases.

Specific issues to account for:

- `reporting.py` counts numeric mismatches as pipeline successes. A numeric mismatch
  could still originate in OCR, cell mapping, or alignment; humans must check it.
- The existing review UI excludes source discrepancies from its adjusted accuracy.
  Correct transcription of a discrepant source still belongs in the PDF extraction
  score. Compute the research metrics from separate extraction/source judgments.
- The default benchmark profile is `source`, which supplies database profile metadata
  to extraction. Use `auto` for the primary PDF-only condition. Report a source-profile
  condition separately as metadata-assisted extraction. Auto's EF 3.0/3.1 uncertainty
  must be reported if claiming correct method identification.
- All 100 records carry a revision-mismatch flag. The model compares the dataset
  version string with a linked PDF URL's `version` parameter. These may belong to
  different version systems. Verify actual registration/revision/date evidence before
  treating those flags as real revision differences or excluding records.
- Offset/limit acquisition selects a contiguous API slice; it is not random sampling.
- Multiple records can share one PDF. They must stay in one split, and repeated
  physical PDF cells must not inflate extraction sample size or confidence.
- Annotation exports have a reviewer name, but the browser stores one annotation
  state per run. Import replaces that state; it does not merge independent reviewers.

## Sampling and separation

| Stage | Proposed unique PDFs | Use |
|---|---:|---|
| Calibration | 6, included in development | Refine instructions; measure labeling time |
| Development | 30 total, including calibration | Diagnose errors and select improvements |
| Locked final evaluation | Initially budget for 150–200 | Estimate performance after freezing the pipeline |

The supplied calibration selection is intentionally enriched for different automated
outcomes. It is useful for learning and cannot estimate population performance.
Previously inspected or development-used PDFs belong to development, including
related revisions. The already reported 40 PDFs should conservatively be treated as
development material unless their exposure history establishes otherwise.

Before selecting the final set, define the population (e.g., supported EPDItaly records
available on a specified snapshot date) and make an inventory of IDs, URLs, source
metadata, and availability. Sample from that frame with a recorded seed. Keep
unavailable/download-failed records in the acquisition accounting; do not silently
replace them with successful downloads. Freeze retrieved JSON and PDFs with hashes.

Group identical PDF hashes, near-duplicate revisions, and closely related declaration
families before splitting. Keep each group entirely in development or final testing.
For claims about unfamiliar templates, add a separately reported template/manufacturer
holdout. A source-specific study does not establish cross-database generalization;
that requires an external source evaluation and, currently, another source adapter.

Within the frame, aim to cover profiles, languages, product categories, single/multiple
products, digital/scanned PDFs, and simple/complex tables. Do not assume every stratum
exists in EPDItaly. Record strata without inspecting extraction outcomes. If difficult
strata are oversampled, report per-stratum results and population estimates using the
known sampling weights. Keep an outcome-selected challenge set separate.

Select the final sample size after the pilot. For scale only, a simple independent
document proportion near 95% with n=200 has an approximate normal 95% margin of
3 percentage points (near 50%, approximately 7 points). Correlation and subgroup
analyses require more data. Thousands of cells in a few PDFs do not replace documents.

## First calibration session

Use `docs/evaluation/calibration_selection.csv` to locate six existing PDFs and their
record reports. These are candidate calibration cases, not verified diagnoses.

1. Assign researcher IDs R1–R4. Each independently transcribes the relevant supported
   PDF result tables for the first two documents, without seeing extractor values,
   database values, automated pass/fail labels, or colleagues' annotations. A
   coordinator should distribute just IDs and PDFs for this stage; the selection
   file's rationale and linked reports disclose automated outcomes.
2. Inventory all eligible tables/products/modules first. Record the printed label,
   value/status, unit, product, scenario, declared basis, page, and table. This detects
   cells missing from BOTH the extraction and database, which diff review alone misses.
3. Compare the independent transcriptions. Resolve ambiguous instructions and write
   concrete examples into the codebook. Save the original annotations unchanged.
4. Divide the remaining four PDFs between rotating pairs for independent transcription.
   Freeze the PDF reference before revealing automated and database results.
5. Review extraction and source comparisons in separate passes. Record error mechanism,
   evidence, and time spent. An uninvolved third researcher adjudicates disagreements;
   unresolved cases remain explicit rather than forcing a label.
6. Estimate minutes per PDF/table/cell, disagreement frequency, and major error classes.
   Use these to choose the feasible full-reference scope and final sample size.

The CSV templates in `docs/evaluation/` are supplemental research worksheets, not
import files for the current HTML UI. Make one copy per reviewer and retain originals.
Use a separate adjudicated file with links back to both initial annotations.

## Four-researcher annotation design

After calibration, assign each document to two independent reviewers, balancing the
six pairs R1/R2, R1/R3, R1/R4, R2/R3, R2/R4, and R3/R4 across strata. The two reviewers
label the same units. Keep a small common four-reviewer subset if the budget allows.
No reviewer sees another's annotations before submitting their own.

The PDF reference must cover all supported cells in each gold-standard document,
including extractions absent from the digital record. If full annotation of the large
set is infeasible, select a probability-sampled subset for exhaustive reference
annotation before reviewing outcomes. Report reference-based extraction metrics for
that subset and automated agreement/coverage for the larger set as separate results.

For database auditing, inspect all flagged discrepancies plus a probability sample
of unflagged cases. Reviewing only flags estimates their precision, not sensitivity
or population prevalence. Sensitivity needs an independently audited sample containing
both flagged and unflagged cases; apply sampling weights when inclusion rates differ.
Report unresolved flags separately and precision bounds if their truth is unknown.

Before adjudication, report exact field agreement for transcription, category counts,
and nominal Krippendorff's alpha for categorical judgments with overlapping reviewer
pairs. Include raw agreement and category prevalence; alpha is not evidence of factual
correctness. Compute intervals at the document/family level. The measurement scale
and agreement statistic must match the labeling task; see
[Artstein and Poesio (2008)](https://aclanthology.org/J08-4004/).

## Minimal codebook

| Field | Allowed judgments / meaning |
|---|---|
| Extraction verdict | correct; incorrect; missing; spurious; uncertain; out_of_scope |
| Source verdict | agrees; confirmed_discrepancy; not_comparable; uncertain; not_assessed |
| Comparison issue | none; wrong_product; wrong_scenario; wrong_revision; wrong_profile; wrong_basis; normalization; tolerance; other |
| Extraction error type | numeric/OCR; indicator; module; unit; product; scenario; table omission; duplicate; provenance; other |

“Correct” requires the value/status AND indicator, module, unit, product, and scenario
to match the adjudicated PDF reference. Score provenance separately unless it is part
of the prespecified primary claim. Preserve literal text as well as normalized values.
Zero, missing, MND, MNR, INA, and AGG are distinct. Do not silently equate A1-A3 with
A1: aggregation requires documented compatible components and basis. Keep missing
method evidence unknown rather than taking the database's method as PDF truth.

For extraction, compare to the number as printed, accepting equivalent decimal/scientific
notation, not an arbitrary percentage error. For database comparison, prespecify unit-
and indicator-appropriate tolerances and display-rounding rules. The current blanket
absolute tolerance of 1e-6 can dominate small-valued indicators. Present a sensitivity
analysis using strict and rounding-aware policies; never tune tolerances on the final
test merely to increase agreement. Avoid percentage errors when the reference is zero.

## Metrics to freeze before final evaluation

- **Extraction:** one-to-one joint cell precision, recall, and F1 against the human PDF
  reference; exact value/status accuracy conditional on correct cell identity; field
  accuracy; proportion of fully correct documents; GWP-specific results. A wrong
  joint cell contributes a false positive and leaves an unmatched reference cell
  (false negative). Count unsupported extra outputs and omitted tables explicitly.
- **Coverage:** eligible PDFs, acquired PDFs, conversion successes, documents with
  usable outputs, comparable record pairs, abstentions, and every failure reason.
  Extraction failures have zero recall on known eligible reference cells; precision
  with no outputs is undefined. Report conditional performance alongside end-to-end
  coverage rather than silently discarding failed documents.
- **Aggregation:** pooled cell scores and equal-document macro scores; counts of unique
  PDFs, document families, database records, and cells. For extraction, count a physical
  source cell once even if several digital records refer to it. For database auditing,
  retain record identity and account for shared-PDF dependence.
- **Database auditing:** confirmed discrepancy precision among flags, flags per record,
  affected-document rate in a representative audited sample, severity and error type;
  sensitivity only where an independent reference supports it. Separately report
  non-comparable revisions and normalization/alignment defects.
- **Efficiency:** cold-start and warm uncached seconds per unique PDF, median and p95,
  pages per minute, peak memory, hardware, workers, model/backend versions, OCR use,
  and reviewer minutes. Cache hits are a separate condition, not extraction speed.

Report 95% confidence intervals by resampling whole independent document families
(or PDFs when appropriate), retaining all their cells/records. Preserve sampling strata
and weights. Use paired resampling for system comparisons on the same documents.

## Development, freezing, and reproducibility

Keep the initial baseline unchanged. Rank development errors by frequency, severity,
and repair effort, then change one component at a time. Useful comparisons include
fallbacks enabled/disabled, OCR conditions, and deterministic versus optional Ollama
product alignment. The benchmark CLI does not currently expose `--no-fallback`;
that comparison needs an evaluation wrapper using the extractor's option.

For the PDF-only benchmark condition, explicitly use `--profile auto --ocr auto
--product-adjudicator none`. Evaluate metadata-assisted and optional LLM alignment
conditions separately. A manual oracle replay is diagnostic, not automated performance.

Use a new run ID for every code/configuration condition. Extraction caches are scoped
to a run and keyed by PDF hash rather than the full configuration. Never change a
condition inside an existing run and assume cached results are recomputed. Audit
cache compatibility before source-profile conditions involving shared PDFs.

Once development is complete, freeze code commit and working-tree changes, dependency
lock, backend/model artifacts, configuration, scope, sampling manifest/seed, label
codebook, tolerances, metrics, and analysis plan. Timestamp the protocol, ideally in a
preregistration. Evaluate the locked test once with prespecified comparisons. Fixes
inspired by its outcomes require a new untouched set for a new confirmatory claim.
This applies to hand-written heuristics as well as trained models; see the discussion
of evaluation leakage in [Kapoor and Narayanan](https://arxiv.org/abs/2207.07048).

Archive raw outputs, independent and adjudicated labels, exclusion reasons, environment
details, and analysis code. Publish manifests/hashes and permitted derived annotations;
source-document redistribution depends on the source's actual permissions. A useful
reporting reference is [Pineau et al., reproducibility program](https://arxiv.org/abs/2003.12206).

## First deliverable and decision

Complete the six-PDF calibration, then produce: a revised codebook, measured annotation
budget, adjudicated examples of extraction errors and source discrepancies, and a ranked
development issue list. Decide the final sample size and full-reference subset using
those results. Do not present the existing automated percentages as publication-ready
accuracy, or the six selected cases as representative prevalence estimates.

Outstanding team decisions: reviewer time budget, all-indicator versus GWP-only scope,
single-source versus external-source claims, and the precision needed for the primary
endpoint. The sample split and final run remain to be carried out.
