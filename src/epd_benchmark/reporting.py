"""Machine-readable and human-readable benchmark reports."""

import csv
import hashlib
import html
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from epd_benchmark.comparison import (
    ERROR_STATUSES,
    INCONSISTENCY_STATUSES,
    NON_DENOMINATOR_STATUSES,
)
from epd_benchmark.models import EvaluationRun, RecordEvaluation

PASS_STATUSES = {"match_exact", "match_within_tolerance", "match_status"}
INFORMATIONAL_STATUSES = {"unexpected_extraction"}
NON_ERROR_STATUSES = PASS_STATUSES | NON_DENOMINATOR_STATUSES | INFORMATIONAL_STATUSES

REVIEW_VERDICTS = (
    ("", "Unreviewed"),
    ("correct_extraction", "Correct extraction"),
    ("extraction_error", "Extraction error"),
    ("source_discrepancy", "Legacy source-only judgment"),
    ("ground_truth_issue", "Ground-truth issue"),
    ("benchmark_issue", "Benchmark/alignment issue"),
    ("not_comparable", "Not comparable"),
    ("uncertain", "Uncertain / needs review"),
)

REVIEW_REASONS = (
    ("", "No reason selected"),
    ("ocr_transcription", "OCR or numeric transcription"),
    ("indicator_mapping", "Indicator mapping"),
    ("module_mapping", "Module or aggregation mapping"),
    ("product_alignment", "Product alignment"),
    ("table_structure", "Table structure/orientation"),
    ("missing_in_pdf", "Indicator/value absent from PDF"),
    ("extra_pdf_cell", "Extra or undeclared PDF cell"),
    ("pdf_database_value", "PDF/database value disagreement"),
    ("version_profile", "Version or profile mismatch"),
    ("ground_truth_normalization", "Ground-truth normalization"),
    ("tolerance_policy", "Tolerance policy"),
    ("other", "Other"),
)


def _cell_summary(evaluated: list[RecordEvaluation]) -> dict:
    """Calculate cell metrics for a collection of evaluated records."""

    expected_diffs = [
        diff
        for record in evaluated
        for diff in record.diffs
        if diff.expected_status is not None and diff.status not in NON_DENOMINATOR_STATUSES
    ]
    all_diffs = [diff for record in evaluated for diff in record.diffs]
    status_counts = Counter(diff.status for diff in all_diffs)
    accepted = sum(diff.status in PASS_STATUSES for diff in expected_diffs)
    pipeline_successes = accepted  # Legacy field: agreement only, not verified accuracy.
    expected_count = len(expected_diffs)
    errors = sum(diff.status in ERROR_STATUSES for diff in all_diffs)
    inconsistencies = sum(diff.status in INCONSISTENCY_STATUSES for diff in all_diffs)
    return {
        "expected_cells": expected_count,
        "accepted_expected_cells": accepted,
        "expected_cell_accuracy": accepted / expected_count if expected_count else None,
        "pipeline_successful_expected_cells": pipeline_successes,
        "pipeline_cell_success_rate": (
            pipeline_successes / expected_count if expected_count else None
        ),
        "reported_error_diffs": errors,
        "reported_inconsistency_diffs": inconsistencies,
        "numeric_inconsistencies": status_counts.get("numeric_mismatch", 0),
        "numeric_differences_unverified": status_counts.get("numeric_mismatch", 0),
        "publication_unknown_cells": status_counts.get("publication_unknown", 0),
        "uncertain_ocr_cells": status_counts.get("uncertain_ocr", 0),
        "metric_interpretation": "Automated PDF/database agreement; extraction accuracy requires human review.",
        "unexpected_pdf_cells": status_counts.get("unexpected_extraction", 0),
        "not_published_expected_cells": status_counts.get("not_published", 0),
        "rounding_ambiguous_cells": status_counts.get("rounding_ambiguous", 0),
        "cells_represented_by_aggregate": status_counts.get("represented_by_aggregate", 0),
        "status_counts": dict(sorted(status_counts.items())),
    }


def _ocr_audit_html(diff) -> str:
    verification = diff.ocr_verification if diff is not None else None
    if verification is None:
        return ""
    evidence = "; ".join(
        f"{r.render_scale:g}x: {r.text!r} (score {r.confidence})" for r in verification.readings
    )
    return (
        "<details><summary>OCR evidence: "
        + html.escape(verification.status)
        + "</summary><p>Original: "
        + html.escape(verification.original_text)
        + "; rereads: "
        + html.escape(evidence)
        + ". "
        + html.escape(verification.reason)
        + "</p></details>"
    )


def _table_audit_html(diff) -> str:
    if diff is None or not (diff.inherited_header_cell_ids or diff.table_link_ids):
        return ""
    evidence = []
    if diff.inherited_header_cell_ids:
        evidence.append("Headers inherited from: " + ", ".join(diff.inherited_header_cell_ids))
    if diff.table_link_ids:
        evidence.append("Table links: " + ", ".join(diff.table_link_ids))
    return (
        "<details><summary>Table continuation evidence</summary><p>"
        + html.escape("; ".join(evidence)) + "</p></details>"
    )


def _record_error_count(record: RecordEvaluation) -> int:
    """Recompute errors under current policy, including for legacy run artifacts."""

    return sum(diff.status in ERROR_STATUSES for diff in record.diffs)


def _record_inconsistency_count(record: RecordEvaluation) -> int:
    """Count comparable PDF/database disagreements, including in legacy runs."""

    return sum(diff.status in INCONSISTENCY_STATUSES for diff in record.diffs)


def _pdf_key(record: RecordEvaluation) -> str:
    """Return a stable identity for one physical PDF, with safe fallbacks."""

    return (
        record.pdf_sha256
        or record.pdf_path
        or record.record.pdf_url
        or f"record:{record.record.record_id}"
    )


def summarize(run: EvaluationRun) -> dict:
    """Calculate explicit unique-PDF, record, and cell-level denominators."""

    if any(record.evaluation_mode != run.evaluation_mode for record in run.records):
        raise ValueError("Cannot combine automated and oracle records in one report.")
    evaluated = [record for record in run.records if record.status == "evaluated"]
    cells = _cell_summary(evaluated)
    pdf_groups: dict[str, list[RecordEvaluation]] = defaultdict(list)
    for record in run.records:
        pdf_groups[_pdf_key(record)].append(record)

    pdf_rows: list[dict] = []
    for pdf_id, records in sorted(pdf_groups.items()):
        evaluated_records = [record for record in records if record.status == "evaluated"]
        pdf_cells = _cell_summary(evaluated_records)
        statuses = Counter(record.status for record in records)
        if len(evaluated_records) == len(records):
            status = "evaluated"
        elif evaluated_records:
            status = "partially_evaluated"
        elif statuses.get("alignment_failed"):
            status = "alignment_failed"
        elif statuses.get("extraction_failed"):
            status = "extraction_failed"
        else:
            status = "normalization_failed"
        pdf_rows.append(
            {
                "pdf_id": pdf_id,
                "pdf_path": next((record.pdf_path for record in records if record.pdf_path), None),
                "status": status,
                "records_total": len(records),
                "records_evaluated": len(evaluated_records),
                "records_with_errors": sum(
                    _record_error_count(record) > 0 for record in evaluated_records
                ),
                "records_with_inconsistencies": sum(
                    _record_inconsistency_count(record) > 0 for record in evaluated_records
                ),
                "has_alignment_failure": bool(statuses.get("alignment_failed")),
                "has_revision_mismatch": any(
                    record.record.revision_match is False for record in records
                ),
                **pdf_cells,
            }
        )

    pdf_accuracies = [
        row["expected_cell_accuracy"]
        for row in pdf_rows
        if row["expected_cell_accuracy"] is not None
    ]
    unique_pdf_level = {
        "pdfs_total": len(pdf_rows),
        "pdfs_evaluated": sum(bool(row["records_evaluated"]) for row in pdf_rows),
        "pdfs_fully_evaluated": sum(row["status"] == "evaluated" for row in pdf_rows),
        "pdfs_with_alignment_failures": sum(row["has_alignment_failure"] for row in pdf_rows),
        "pdfs_with_revision_mismatches": sum(row["has_revision_mismatch"] for row in pdf_rows),
        "pdfs_with_errors": sum(row["records_with_errors"] > 0 for row in pdf_rows),
        "pdfs_with_inconsistencies": sum(
            row["records_with_inconsistencies"] > 0 for row in pdf_rows
        ),
        "macro_expected_cell_accuracy": (
            sum(pdf_accuracies) / len(pdf_accuracies) if pdf_accuracies else None
        ),
        "pdfs": pdf_rows,
    }
    record_level = {
        "records_total": len(run.records),
        "records_evaluated": len(evaluated),
        "records_extraction_failed": sum(
            record.status == "extraction_failed" for record in run.records
        ),
        "records_alignment_failed": sum(
            record.status == "alignment_failed" for record in run.records
        ),
        "records_source_or_normalization_failed": sum(
            record.status == "normalization_failed" for record in run.records
        ),
        "records_with_errors": sum(_record_error_count(record) > 0 for record in evaluated),
        "records_with_inconsistencies": sum(
            _record_inconsistency_count(record) > 0 for record in evaluated
        ),
        "records_with_revision_mismatches": sum(
            record.record.revision_match is False for record in run.records
        ),
        "records_with_ambiguities": sum(record.ambiguous_count > 0 for record in evaluated),
        **cells,
    }
    return {
        "adjudication_outcomes": dict(
            Counter(
                r.product_alignment.adjudication.status
                for r in run.records
                if r.product_alignment and r.product_alignment.adjudication
            )
        ),
        "run_id": run.run_id,
        "extraction_backend": run.extraction_backend,
        "extraction_features": run.extraction_features,
        "evaluation_mode": run.evaluation_mode,
        "source": evaluated[0].record.source if evaluated else None,
        "records_total": record_level["records_total"],
        "records_evaluated": record_level["records_evaluated"],
        "records_extraction_failed": record_level["records_extraction_failed"],
        "records_alignment_failed": record_level["records_alignment_failed"],
        "records_source_or_normalization_failed": record_level[
            "records_source_or_normalization_failed"
        ],
        "documents_total": unique_pdf_level["pdfs_total"],
        "documents_evaluated": unique_pdf_level["pdfs_evaluated"],
        "documents_extraction_failed": sum(
            row["status"] == "extraction_failed" for row in pdf_rows
        ),
        "documents_alignment_failed": unique_pdf_level["pdfs_with_alignment_failures"],
        "documents_source_or_normalization_failed": sum(
            row["status"] == "normalization_failed" for row in pdf_rows
        ),
        "records_with_errors": record_level["records_with_errors"],
        "records_with_inconsistencies": record_level["records_with_inconsistencies"],
        "records_with_revision_mismatches": record_level["records_with_revision_mismatches"],
        "records_with_ambiguities": record_level["records_with_ambiguities"],
        **cells,
        # Backward-compatible name; these are informational PDF cells, not errors.
        "unexpected_extractions": cells["unexpected_pdf_cells"],
        "record_level": record_level,
        "unique_pdf_level": unique_pdf_level,
        "tolerance": run.tolerance.model_dump(mode="json"),
    }


def _display(value: object) -> str:
    return "—" if value is None else str(value)


def _value_or_status(value: object, status: object) -> object:
    return value if value is not None else status


def _percentage(value: Decimal | None) -> str:
    """Display a fractional value as a percentage without implying false precision."""

    if value is None:
        return "—"
    return f"{format(value * Decimal('100'), '.6g')}%"


def _record_html(record: RecordEvaluation) -> str:
    rows = []
    for diff in record.diffs:
        if diff.status in PASS_STATUSES:
            css_class = "pass"
        elif diff.status in INCONSISTENCY_STATUSES:
            css_class = "inconsistency"
        elif diff.status in NON_ERROR_STATUSES:
            css_class = "info"
        else:
            css_class = "error"
        if diff.alignment_ambiguous:
            css_class += " ambiguous"
        location = f"page {diff.page_no or '—'}, table {_display(diff.table_index)}"
        rows.append(
            "<tr class='{css}' data-status='{status}'>"
            "<td>{indicator}</td><td>{module}</td><td>{scenario}</td><td>{product}</td>"
            "<td>{expected}</td><td>{extracted}</td><td>{delta}</td><td>{percentage}</td>"
            "<td><code>{status}</code>{ambiguous}</td><td>{location}</td><td>{basis}</td>"
            "<td>{message}</td></tr>".format(
                css=css_class,
                status=html.escape(diff.status),
                indicator=html.escape(diff.indicator_code),
                module=html.escape(diff.module),
                scenario=html.escape(_display(diff.scenario)),
                product=html.escape(_display(diff.product)),
                expected=html.escape(
                    _display(_value_or_status(diff.expected_value, diff.expected_status))
                ),
                extracted=html.escape(
                    _display(_value_or_status(diff.extracted_value, diff.extracted_status))
                )
                + _ocr_audit_html(diff) + _table_audit_html(diff),
                delta=html.escape(_display(diff.absolute_error)),
                percentage=html.escape(_percentage(diff.relative_error)),
                ambiguous=(
                    f" <span title='Candidates: {diff.candidate_count}'>ambiguous</span>"
                    if diff.alignment_ambiguous
                    else ""
                ),
                basis=html.escape(_display(diff.comparison_basis)),
                location=html.escape(location),
                message=html.escape(diff.message or ""),
            )
        )
    source_link = html.escape(record.record.dataset_url, quote=True)
    pdf_link = html.escape(record.record.pdf_url or "", quote=True)
    warning_list = "".join(f"<li>{html.escape(warning)}</li>" for warning in record.warnings)
    warning_details = (
        "<details><summary>Normalization/extraction warnings "
        f"({len(record.warnings)})</summary><ul>{warning_list}</ul></details>"
        if record.warnings
        else ""
    )
    alignment = record.product_alignment
    alignment_details = ""
    if alignment is not None:
        candidate_rows = "".join(
            "<li><code>{context}</code> {product} — score {score:.3f}; "
            "evidence: {evidence}; pages: {pages}</li>".format(
                context=html.escape(candidate.context_id),
                product=html.escape(candidate.product),
                score=candidate.score,
                evidence=html.escape(", ".join(candidate.evidence) or "none"),
                pages=html.escape(", ".join(map(str, candidate.page_numbers)) or "—"),
            )
            for candidate in alignment.candidates
        )
        attempt_details = (
            "<p>LLM adjudication: <code>"
            + html.escape(alignment.adjudication.model_dump_json())
            + "</code></p>"
            if alignment.adjudication
            else ""
        )
        alignment_details = (
            "<details><summary>Product alignment: "
            f"{html.escape(alignment.method)} — "
            f"{html.escape(alignment.selected_product or 'abstained')}</summary>"
            f"<p>{html.escape(alignment.reason or '')}</p>{attempt_details}<ul>{candidate_rows}</ul></details>"
        )
    status_options = "".join(
        f"<option>{html.escape(status)}</option>"
        for status in sorted({diff.status for diff in record.diffs})
    )
    return _page(
        f"EPD diff — {record.record.name}",
        f"""
<p><a href="../report.html">← Aggregate report</a></p>
<h1>{html.escape(record.record.name)}</h1>
<p><strong>Record:</strong> {html.escape(record.record.record_id)} ·
<strong>Version:</strong> {html.escape(_display(record.record.version))} ·
<strong>PDF version:</strong> {html.escape(_display(record.record.pdf_version))} ·
<strong>Revision match:</strong> {html.escape(_display(record.record.revision_match))} ·
<strong>Profile:</strong> {html.escape(record.record.profile)}</p>
<p><a href="{source_link}">Digital source record</a>
{f' · <a href="{pdf_link}">Official source PDF</a>' if pdf_link else ""}</p>
<p><strong>Extraction errors:</strong> {_record_error_count(record)} ·
<strong>unverified PDF/database differences:</strong> {_record_inconsistency_count(record)} ·
<strong>Ambiguous alignments:</strong> {record.ambiguous_count} ·
<strong>Expected cells:</strong> {record.expected_count}</p>
{warning_details}
{alignment_details}
<label>Status <select id="status-filter"><option value="">all</option>
{status_options}
</select></label>
<label> Search <input id="search" type="search" placeholder="indicator, module, message"></label>
<table id="diff-table"><thead><tr><th>Indicator</th><th>Module</th><th>Scenario</th><th>Product</th>
<th>Database</th><th>Extracted</th><th>|Δ|</th>
<th title="|PDF − database| / |database| × 100">Percentage error</th>
<th>Result</th><th>Location</th>
<th>Basis</th><th>Explanation</th></tr></thead><tbody>{"".join(rows)}</tbody></table>
<script>
const statusFilter = document.getElementById('status-filter');
const search = document.getElementById('search');
function filterRows() {{
  const status = statusFilter.value;
  const query = search.value.toLowerCase();
  for (const row of document.querySelectorAll('#diff-table tbody tr')) {{
    row.hidden = (status && row.dataset.status !== status) ||
                 (query && !row.textContent.toLowerCase().includes(query));
  }}
}}
statusFilter.addEventListener('change', filterRows);
search.addEventListener('input', filterRows);
</script>
""",
    )


def _review_key(record_id: str, payload: dict[str, object]) -> str:
    identity = json.dumps(
        {"record_id": record_id, **payload},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def _review_rows(run: EvaluationRun) -> tuple[str, list[tuple[str, str]], list[str]]:
    rows: list[str] = []
    records: list[tuple[str, str]] = []
    statuses: set[str] = set()
    for record in run.records:
        record_id = record.record.record_id
        record_name = record.record.name
        records.append((record_id, record_name))
        key_occurrences: Counter[str] = Counter()
        source_link = html.escape(record.record.dataset_url, quote=True)
        pdf_link = html.escape(record.record.pdf_url or "", quote=True)
        diffs = record.diffs or [None]
        for diff in diffs:
            if diff is None:
                indicator = module = scenario = product = expected = extracted = ""
                absolute_error = percentage_error = ""
                status = record.status
                location = "record level"
                message = record.error or "Record was not evaluated at cell level."
                has_expected = has_extraction = False
                key_payload: dict[str, object] = {"record_status": record.status}
            else:
                indicator = diff.indicator_code
                module = diff.module
                scenario = _display(diff.scenario)
                product = _display(diff.product)
                expected = _display(_value_or_status(diff.expected_value, diff.expected_status))
                extracted = _display(_value_or_status(diff.extracted_value, diff.extracted_status))
                absolute_error = _display(diff.absolute_error)
                percentage_error = _percentage(diff.relative_error)
                status = diff.status
                location = f"page {_display(diff.page_no)}, table {_display(diff.table_index)}"
                message = diff.message or ""
                has_expected = diff.expected_status is not None
                has_extraction = diff.extracted_status is not None
                key_payload = {
                    "indicator": indicator,
                    "module": module,
                    "scenario": diff.scenario,
                    "product": diff.product,
                    "expected_raw": diff.expected_raw,
                    "extracted_raw": diff.extracted_raw,
                    "page": diff.page_no,
                    "table": diff.table_index,
                    "basis": diff.comparison_basis,
                }
            statuses.add(status)
            base_review_key = _review_key(record_id, key_payload)
            occurrence = key_occurrences[base_review_key]
            key_occurrences[base_review_key] += 1
            review_key = (
                base_review_key
                if occurrence == 0
                else _review_key(record_id, {**key_payload, "occurrence": occurrence})
            )
            search = " ".join(
                (
                    record_name,
                    indicator,
                    module,
                    scenario,
                    product,
                    expected,
                    extracted,
                    absolute_error,
                    percentage_error,
                    status,
                    location,
                    message,
                )
            ).casefold()
            record_links = (
                f"<a href='records/{html.escape(record_id)}.html'>{html.escape(record_name)}</a>"
                f"<br><a href='{source_link}' target='_blank' rel='noopener'>DB</a>"
                + (
                    f" · <a href='{pdf_link}' target='_blank' rel='noopener'>PDF</a>"
                    if pdf_link
                    else ""
                )
            )
            rows.append(
                "<tr class='review-row' "
                f"data-review-key='{review_key}' "
                f"data-record-id='{html.escape(record_id, quote=True)}' "
                f"data-record-name='{html.escape(record_name, quote=True)}' "
                f"data-indicator='{html.escape(indicator, quote=True)}' "
                f"data-module='{html.escape(module, quote=True)}' "
                f"data-scenario='{html.escape(scenario, quote=True)}' "
                f"data-product='{html.escape(product, quote=True)}' "
                f"data-status='{html.escape(status, quote=True)}' "
                f"data-expected='{html.escape(expected, quote=True)}' "
                f"data-extracted='{html.escape(extracted, quote=True)}' "
                f"data-absolute-error='{html.escape(absolute_error, quote=True)}' "
                f"data-percentage-error='{html.escape(percentage_error, quote=True)}' "
                f"data-location='{html.escape(location, quote=True)}' "
                f"data-message='{html.escape(message, quote=True)}' "
                f"data-has-expected='{int(has_expected)}' "
                f"data-has-extraction='{int(has_extraction)}' "
                f"data-search='{html.escape(search, quote=True)}'>"
                f"<td>{record_links}</td><td>{html.escape(indicator or '—')}</td>"
                f"<td>{html.escape(module or '—')}</td>"
                f"<td>{html.escape(scenario)}<br><small>{html.escape(product)}</small></td>"
                f"<td>{html.escape(expected)}</td><td>{html.escape(extracted)}"
                f"{_ocr_audit_html(diff)}{_table_audit_html(diff)}</td>"
                f"<td>{html.escape(absolute_error)}</td>"
                f"<td>{html.escape(percentage_error)}</td>"
                f"<td><code>{html.escape(status)}</code><br><small>{html.escape(message)}</small></td>"
                f"<td>{html.escape(location)}</td>"
                "<td><select class='review-verdict' aria-label='Extraction verdict'></select></td>"
                "<td><select class='review-source' aria-label='Source agreement verdict'></select></td>"
                "<td><select class='review-reason' aria-label='Error type'></select></td>"
                "<td><input class='review-note' type='text' aria-label='Review note' "
                "placeholder='Optional note'></td></tr>"
            )
    return "".join(rows), list(dict.fromkeys(records)), sorted(statuses)


def _human_review_html(run: EvaluationRun) -> str:
    rows, records, statuses = _review_rows(run)
    record_options = "".join(
        f"<option value='{html.escape(record_id, quote=True)}'>"
        f"{html.escape(record_name)} ({html.escape(record_id[:8])})</option>"
        for record_id, record_name in records
    )
    status_options = "".join(
        f"<option value='{html.escape(status, quote=True)}'>{html.escape(status)}</option>"
        for status in statuses
    )
    template = r"""
<section id="human-review">
<h2>Human review and adjudicated metrics</h2>
<p>Labels are stored in this browser for this run. Export the review JSON regularly; importing it
restores labels on another browser or regenerated copy of the same run. Raw benchmark results are
never modified by these annotations. Judge extraction and source agreement separately: a correct
extraction can reveal a confirmed database discrepancy.</p>
<div id="review-metrics" class="review-metrics">
  <div class="metric"><strong id="metric-reviewed">0</strong><br>reviewed rows</div>
  <div class="metric"><strong id="metric-remaining">0</strong><br>unreviewed rows</div>
  <div class="metric"><strong id="metric-comparable">0</strong><br>adjudicated expected cells</div>
  <div class="metric"><strong id="metric-correct">0</strong><br>correct expected cells</div>
  <div class="metric"><strong id="metric-errors">0</strong><br>extraction errors</div>
  <div class="metric"><strong id="metric-accuracy">—</strong><br>human expected-cell accuracy</div>
  <div class="metric"><strong id="metric-false-positive">0</strong><br>false-positive extras</div>
  <div class="metric"><strong id="metric-excluded">0</strong><br>excluded/non-comparable</div>
  <div class="metric"><strong id="metric-uncertain">0</strong><br>uncertain rows</div>
  <div class="metric"><strong id="metric-source-discrepancies">0</strong><br>confirmed source discrepancies</div>
</div>
<div class="review-toolbar">
  <label>Reviewer <input id="reviewer-name" type="text" placeholder="Name or initials"></label>
  <label>Record <select id="review-record-filter"><option value="">all</option>__RECORD_OPTIONS__</select></label>
  <label>Automated result <select id="review-status-filter"><option value="">all</option>__STATUS_OPTIONS__</select></label>
  <label>Human verdict <select id="review-verdict-filter"></select></label>
  <label>Error type <select id="review-reason-filter"></select></label>
  <label>Review state <select id="review-state-filter">
    <option value="">all</option><option value="unreviewed">unreviewed</option>
    <option value="reviewed">reviewed</option></select></label>
  <label>Search <input id="review-search" type="search" placeholder="record, indicator, value, message"></label>
</div>
<div class="review-toolbar bulk-toolbar">
  <strong>Bulk-label visible rows:</strong>
  <select id="bulk-verdict"></select><select id="bulk-reason"></select>
  <button id="bulk-apply" type="button">Apply to visible rows</button>
  <span id="visible-count"></span>
</div>
<div class="review-toolbar">
  <button id="export-review-json" type="button">Export review JSON</button>
  <button id="export-review-csv" type="button">Export reviewed CSV</button>
  <button id="import-review" type="button">Import review JSON</button>
  <input id="import-review-file" type="file" accept="application/json,.json" hidden>
  <button id="clear-review" type="button">Clear this run's labels</button>
</div>
<div class="review-table-wrap"><table id="review-table"><thead><tr>
<th>Record/source</th><th>Indicator</th><th>Module</th><th>Scenario/product</th>
<th>Database</th><th>Extracted</th><th>|Δ|</th>
<th title="|PDF − database| / |database| × 100">Percentage error</th>
<th>Automated result</th><th>Location</th>
<th>Extraction verdict</th><th>Source agreement</th><th>Error type</th><th>Note</th>
</tr></thead><tbody>__REVIEW_ROWS__</tbody></table></div>
</section>
<script>
(() => {
  const RUN_ID = __RUN_ID__;
  const STORAGE_KEY = `epd-human-review:${RUN_ID}:v1`;
  const VERDICTS = __VERDICTS__;
  const SOURCE_VERDICTS = [['', 'Not assessed'], ['agrees', 'PDF/database agree'], ['confirmed_discrepancy', 'Confirmed PDF/database discrepancy'], ['not_comparable', 'Sources not comparable'], ['uncertain', 'Uncertain']];
  const REASONS = __REASONS__;
  const rows = Array.from(document.querySelectorAll('#review-table .review-row'));
  const exclusionVerdicts = new Set([
    'source_discrepancy', 'ground_truth_issue', 'benchmark_issue', 'not_comparable'
  ]);
  let state = {schema_version: '2', run_id: RUN_ID, reviewer: '', annotations: {}};

  function addOptions(select, options, leading) {
    select.replaceChildren();
    if (leading) select.add(new Option(leading[1], leading[0]));
    for (const [value, label] of options) select.add(new Option(label, value));
  }
  function loadState() {
    try {
      const saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
      if (saved && saved.run_id === RUN_ID && saved.annotations) state = saved;
    } catch (error) { console.warn('Could not load human review state', error); }
  }
  function persist() {
    state.reviewer = document.getElementById('reviewer-name').value.trim();
    state.schema_version = '2';
    state.updated_at = new Date().toISOString();
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
  }
  function applyAnnotation(row) {
    const annotation = state.annotations[row.dataset.reviewKey] || {};
    row.querySelector('.review-verdict').value = annotation.verdict || '';
    row.querySelector('.review-source').value = annotation.source_verdict || '';
    row.querySelector('.review-reason').value = annotation.reason || '';
    row.querySelector('.review-note').value = annotation.note || '';
    row.dataset.verdict = annotation.verdict || '';
    row.dataset.reason = annotation.reason || '';
  }
  function updateAnnotation(row, refresh = true) {
    const annotation = {
      verdict: row.querySelector('.review-verdict').value,
      source_verdict: row.querySelector('.review-source').value,
      reason: row.querySelector('.review-reason').value,
      note: row.querySelector('.review-note').value.trim(),
      reviewed_at: new Date().toISOString()
    };
    if (annotation.verdict || annotation.source_verdict || annotation.reason || annotation.note) {
      state.annotations[row.dataset.reviewKey] = annotation;
    } else {
      delete state.annotations[row.dataset.reviewKey];
    }
    applyAnnotation(row);
    if (refresh) {
      persist();
      filterRows();
      updateMetrics();
    }
  }
  function calculateMetrics() {
    let reviewed = 0, comparable = 0, correct = 0, errors = 0;
    let falsePositive = 0, excluded = 0, uncertain = 0;
    let sourceReviewed = 0, sourceDiscrepancies = 0;
    for (const row of rows) {
      const source = (state.annotations[row.dataset.reviewKey] || {}).source_verdict;
      if (source) sourceReviewed += 1;
      if (source === 'confirmed_discrepancy') sourceDiscrepancies += 1;
      const verdict = row.dataset.verdict || '';
      if (!verdict) continue;
      reviewed += 1;
      const hasExpected = row.dataset.hasExpected === '1';
      const hasExtraction = row.dataset.hasExtraction === '1';
      if (hasExpected && (verdict === 'correct_extraction' || verdict === 'extraction_error')) {
        comparable += 1;
        if (verdict === 'correct_extraction') correct += 1;
        else errors += 1;
      }
      if (!hasExpected && hasExtraction && verdict === 'extraction_error') falsePositive += 1;
      if (exclusionVerdicts.has(verdict)) excluded += 1;
      if (verdict === 'uncertain') uncertain += 1;
    }
    return {
      reviewed, remaining: rows.length - reviewed, comparable, correct, errors,
      accuracy: comparable ? correct / comparable : null,
      false_positive_extras: falsePositive, excluded, uncertain,
      source_reviewed: sourceReviewed, confirmed_source_discrepancies: sourceDiscrepancies
    };
  }
  function updateMetrics() {
    const metrics = calculateMetrics();
    document.getElementById('metric-reviewed').textContent = metrics.reviewed;
    document.getElementById('metric-remaining').textContent = metrics.remaining;
    document.getElementById('metric-comparable').textContent = metrics.comparable;
    document.getElementById('metric-correct').textContent = metrics.correct;
    document.getElementById('metric-errors').textContent = metrics.errors;
    document.getElementById('metric-accuracy').textContent =
      metrics.accuracy === null ? '—' : `${(metrics.accuracy * 100).toFixed(2)}%`;
    document.getElementById('metric-false-positive').textContent = metrics.false_positive_extras;
    document.getElementById('metric-excluded').textContent = metrics.excluded;
    document.getElementById('metric-uncertain').textContent = metrics.uncertain;
    document.getElementById('metric-source-discrepancies').textContent = metrics.confirmed_source_discrepancies;
  }
  function filterRows() {
    const record = document.getElementById('review-record-filter').value;
    const status = document.getElementById('review-status-filter').value;
    const verdict = document.getElementById('review-verdict-filter').value;
    const reason = document.getElementById('review-reason-filter').value;
    const reviewState = document.getElementById('review-state-filter').value;
    const query = document.getElementById('review-search').value.trim().toLowerCase();
    let visible = 0;
    for (const row of rows) {
      const isReviewed = Boolean(row.dataset.verdict);
      row.hidden = Boolean(
        (record && row.dataset.recordId !== record) ||
        (status && row.dataset.status !== status) ||
        (verdict && row.dataset.verdict !== verdict) ||
        (reason && row.dataset.reason !== reason) ||
        (reviewState === 'reviewed' && !isReviewed) ||
        (reviewState === 'unreviewed' && isReviewed) ||
        (query && !row.dataset.search.includes(query))
      );
      if (!row.hidden) visible += 1;
    }
    document.getElementById('visible-count').textContent = `${visible} visible rows`;
  }
  function cellData(row) {
    const annotation = state.annotations[row.dataset.reviewKey] || {};
    return {
      review_key: row.dataset.reviewKey,
      record_id: row.dataset.recordId,
      record_name: row.dataset.recordName,
      indicator: row.dataset.indicator,
      module: row.dataset.module,
      scenario: row.dataset.scenario,
      product: row.dataset.product,
      automated_status: row.dataset.status,
      expected: row.dataset.expected,
      extracted: row.dataset.extracted,
      absolute_error: row.dataset.absoluteError,
      percentage_error: row.dataset.percentageError,
      location: row.dataset.location,
      automated_message: row.dataset.message,
      has_expected: row.dataset.hasExpected === '1',
      has_extraction: row.dataset.hasExtraction === '1',
      reviewer: state.reviewer || '',
      verdict: annotation.verdict || '',
      source_verdict: annotation.source_verdict || '',
      reason: annotation.reason || '',
      note: annotation.note || '',
      reviewed_at: annotation.reviewed_at || ''
    };
  }
  function download(filename, contents, type) {
    const url = URL.createObjectURL(new Blob([contents], {type}));
    const link = Object.assign(document.createElement('a'), {href: url, download: filename});
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function exportJson() {
    persist();
    const reviewedCells = rows.map(cellData).filter(cell => cell.verdict || cell.source_verdict || cell.reason || cell.note);
    const payload = {
      schema_version: '2', run_id: RUN_ID, reviewer: state.reviewer || '',
      exported_at: new Date().toISOString(), metrics: calculateMetrics(),
      annotations: state.annotations, reviewed_cells: reviewedCells
    };
    download(`${RUN_ID}-human-review.json`, JSON.stringify(payload, null, 2), 'application/json');
  }
  function csvValue(value) { return `"${String(value ?? '').replaceAll('"', '""')}"`; }
  function exportCsv() {
    const cells = rows.map(cellData).filter(cell => cell.verdict || cell.source_verdict || cell.reason || cell.note);
    const fields = [
      'review_key','record_id','record_name','indicator','module','scenario','product',
      'automated_status','expected','extracted','absolute_error','percentage_error','location',
      'reviewer','verdict','source_verdict','reason','note','reviewed_at'
    ];
    const lines = [fields.map(csvValue).join(',')];
    for (const cell of cells) lines.push(fields.map(field => csvValue(cell[field])).join(','));
    download(`${RUN_ID}-human-review.csv`, lines.join('\n'), 'text/csv;charset=utf-8');
  }

  loadState();
  document.getElementById('reviewer-name').value = state.reviewer || '';
  for (const row of rows) {
    addOptions(row.querySelector('.review-verdict'), VERDICTS);
    addOptions(row.querySelector('.review-source'), SOURCE_VERDICTS);
    addOptions(row.querySelector('.review-reason'), REASONS);
    applyAnnotation(row);
    row.querySelectorAll('select,input').forEach(control => {
      control.addEventListener('change', () => updateAnnotation(row));
    });
  }
  addOptions(document.getElementById('review-verdict-filter'), VERDICTS.slice(1), ['', 'all']);
  addOptions(document.getElementById('review-reason-filter'), REASONS.slice(1), ['', 'all']);
  addOptions(document.getElementById('bulk-verdict'), VERDICTS, ['__keep__', 'keep verdict']);
  addOptions(document.getElementById('bulk-reason'), REASONS, ['__keep__', 'keep error type']);
  document.querySelectorAll('#human-review input:not(.review-note), #human-review select').forEach(
    control => {
      if (!control.closest('tbody') && !control.closest('.bulk-toolbar')) {
        control.addEventListener('input', filterRows);
        control.addEventListener('change', filterRows);
      }
    }
  );
  document.getElementById('reviewer-name').addEventListener('input', persist);
  document.getElementById('bulk-apply').addEventListener('click', () => {
    const visibleRows = rows.filter(row => !row.hidden);
    if (!visibleRows.length) return;
    if (!confirm(`Apply labels to ${visibleRows.length} visible rows?`)) return;
    const verdict = document.getElementById('bulk-verdict').value;
    const reason = document.getElementById('bulk-reason').value;
    for (const row of visibleRows) {
      if (verdict !== '__keep__') row.querySelector('.review-verdict').value = verdict;
      if (reason !== '__keep__') row.querySelector('.review-reason').value = reason;
      updateAnnotation(row, false);
    }
    persist(); filterRows(); updateMetrics();
  });
  document.getElementById('export-review-json').addEventListener('click', exportJson);
  document.getElementById('export-review-csv').addEventListener('click', exportCsv);
  document.getElementById('import-review').addEventListener('click', () =>
    document.getElementById('import-review-file').click());
  document.getElementById('import-review-file').addEventListener('change', async event => {
    const file = event.target.files[0];
    if (!file) return;
    try {
      const imported = JSON.parse(await file.text());
      if (imported.run_id && imported.run_id !== RUN_ID &&
          !confirm(`This review is for ${imported.run_id}. Import it into ${RUN_ID} anyway?`)) return;
      if (!imported.annotations) throw new Error('No annotations object found');
      state.annotations = imported.annotations;
      state.reviewer = imported.reviewer || state.reviewer || '';
      document.getElementById('reviewer-name').value = state.reviewer;
      rows.forEach(applyAnnotation); persist(); filterRows(); updateMetrics();
    } catch (error) { alert(`Could not import review: ${error.message}`); }
    event.target.value = '';
  });
  document.getElementById('clear-review').addEventListener('click', () => {
    if (!confirm(`Clear all human labels for ${RUN_ID}? Export first if needed.`)) return;
    state = {schema_version: '2', run_id: RUN_ID, reviewer: '', annotations: {}};
    localStorage.removeItem(STORAGE_KEY);
    document.getElementById('reviewer-name').value = '';
    rows.forEach(applyAnnotation); filterRows(); updateMetrics();
  });
  filterRows(); updateMetrics();
})();
</script>
"""
    return (
        template.replace("__RUN_ID__", json.dumps(run.run_id))
        .replace("__VERDICTS__", json.dumps(REVIEW_VERDICTS))
        .replace("__REASONS__", json.dumps(REVIEW_REASONS))
        .replace("__RECORD_OPTIONS__", record_options)
        .replace("__STATUS_OPTIONS__", status_options)
        .replace("__REVIEW_ROWS__", rows)
    )


def _page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{html.escape(title)}</title><style>
body{{font:15px system-ui,sans-serif;max-width:1500px;margin:2rem auto;
padding:0 1rem;color:#202124}}
table{{border-collapse:collapse;width:100%;margin-top:1rem}}
th,td{{border:1px solid #ddd;padding:.45rem;text-align:left}}
th{{background:#f4f5f6;position:sticky;top:0}}
tr.error{{background:#fff0f0}}tr.pass{{background:#f2fff4}}tr.info{{background:#f3f6fa}}
tr.inconsistency{{background:#fff8e6}}
tr.ambiguous{{box-shadow:inset 4px 0 #d98b00}}code{{font-size:.85em}}label{{margin-right:1rem}}
.metric{{display:inline-block;padding:.7rem 1rem;margin:.25rem;
background:#f4f5f6;border-radius:.3rem}}
.review-metrics{{display:flex;flex-wrap:wrap;margin:.75rem 0}}
.review-toolbar{{display:flex;flex-wrap:wrap;align-items:end;gap:.65rem;margin:.75rem 0;
padding:.75rem;background:#f4f5f6;border-radius:.35rem}}
.review-toolbar label{{display:flex;flex-direction:column;gap:.2rem;margin:0}}
.review-toolbar input,.review-toolbar select,.review-toolbar button,
.review-table-wrap input,.review-table-wrap select{{font:inherit;padding:.35rem}}
.review-table-wrap{{max-height:75vh;overflow:auto;border:1px solid #ddd}}
.review-table-wrap table{{margin-top:0;min-width:1550px}}
.review-table-wrap th{{z-index:1}}
.review-table-wrap td{{vertical-align:top}}
.review-note{{min-width:14rem}}
.review-verdict,.review-reason{{max-width:13rem}}
.review-row[data-verdict="correct_extraction"]{{background:#edfaef}}
.review-row[data-verdict="extraction_error"]{{background:#ffe7e7}}
.review-row[data-verdict="source_discrepancy"],
.review-row[data-verdict="ground_truth_issue"],
.review-row[data-verdict="benchmark_issue"],
.review-row[data-verdict="not_comparable"]{{background:#fff7d6}}
.review-row[data-verdict="uncertain"]{{background:#eef2ff}}
.review-row small{{color:#555}}
a{{color:#075db3}}
</style></head><body>{body}</body></html>"""


def _write_diffs_csv(path: Path, run: EvaluationRun) -> None:
    fields = [
        "evaluation_mode",
        "record_id",
        "record_name",
        "indicator",
        "module",
        "scenario",
        "status",
        "expected",
        "extracted",
        "absolute_error",
        "relative_error",
        "tolerance",
        "ambiguous",
        "candidate_count",
        "page",
        "table",
        "orientation",
        "product",
        "product_context_id",
        "slot_id",
        "source_cell_ids",
        "inherited_header_cell_ids",
        "table_link_ids",
        "comparison_basis",
        "verification_state",
        "ocr_verification",
        "inconsistency_kind",
        "related_indicator",
        "message",
    ]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in run.records:
            for diff in record.diffs:
                writer.writerow(
                    {
                        "evaluation_mode": run.evaluation_mode,
                        "record_id": record.record.record_id,
                        "record_name": record.record.name,
                        "indicator": diff.indicator_code,
                        "module": diff.module,
                        "scenario": diff.scenario,
                        "status": diff.status,
                        "expected": _value_or_status(diff.expected_value, diff.expected_status),
                        "extracted": _value_or_status(diff.extracted_value, diff.extracted_status),
                        "absolute_error": diff.absolute_error,
                        "relative_error": diff.relative_error,
                        "tolerance": diff.applied_tolerance,
                        "ambiguous": diff.alignment_ambiguous,
                        "candidate_count": diff.candidate_count,
                        "page": diff.page_no,
                        "table": diff.table_index,
                        "orientation": diff.orientation,
                        "product": diff.product,
                        "product_context_id": diff.product_context_id,
                        "slot_id": diff.slot_id,
                        "source_cell_ids": json.dumps(diff.source_cell_ids),
                        "inherited_header_cell_ids": json.dumps(diff.inherited_header_cell_ids),
                        "table_link_ids": json.dumps(diff.table_link_ids),
                        "comparison_basis": diff.comparison_basis,
                        "verification_state": diff.verification_state,
                        "ocr_verification": diff.ocr_verification.model_dump_json()
                        if diff.ocr_verification
                        else "",
                        "inconsistency_kind": diff.inconsistency_kind,
                        "related_indicator": diff.related_indicator_code,
                        "message": diff.message,
                    }
                )


def generate_report(run: EvaluationRun, run_dir: Path) -> dict:
    """Write aggregate reports and one filterable HTML diff per source record."""

    run_dir = run_dir.resolve()
    reports_dir = run_dir / "reports"
    records_dir = reports_dir / "records"
    records_dir.mkdir(parents=True, exist_ok=True)
    summary = summarize(run)
    (reports_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    _write_diffs_csv(reports_dir / "diffs.csv", run)

    indicator_stats: dict[str, Counter] = defaultdict(Counter)
    record_rows = []
    for record in run.records:
        for diff in record.diffs:
            indicator_stats[diff.indicator_code][diff.status] += 1
        detail_name = f"{record.record.record_id}.html"
        (records_dir / detail_name).write_text(_record_html(record), encoding="utf-8")
        current_error_count = _record_error_count(record)
        current_inconsistency_count = _record_inconsistency_count(record)
        css = (
            "error"
            if current_error_count or record.status != "evaluated"
            else "inconsistency"
            if current_inconsistency_count
            else "pass"
        )
        record_rows.append(
            f"<tr class='{css}'><td><a href='records/{html.escape(detail_name)}'>"
            f"{html.escape(record.record.name)}</a></td><td>{html.escape(record.status)}</td>"
            f"<td>{record.expected_count}</td><td>{current_error_count}</td>"
            f"<td>{current_inconsistency_count}</td>"
            f"<td>{record.ambiguous_count}</td><td>{html.escape(record.error or '')}</td></tr>"
        )
    indicator_rows = "".join(
        f"<tr><td>{html.escape(indicator)}</td><td>{sum(counts.values())}</td>"
        f"<td>{sum(count for status, count in counts.items() if status in PASS_STATUSES)}</td>"
        f"<td>{sum(count for status, count in counts.items() if status in ERROR_STATUSES)}"
        f"</td><td>{sum(count for status, count in counts.items() if status in INCONSISTENCY_STATUSES)}"
        "</td></tr>"
        for indicator, counts in sorted(indicator_stats.items())
    )
    unique_pdf_rows = "".join(
        "<tr><td><code>{pdf_id}</code></td><td>{status}</td><td>{records}</td>"
        "<td>{evaluated}</td><td>{expected}</td><td>{accepted}</td><td>{accuracy}</td>"
        "<td>{errors}</td><td>{inconsistencies}</td><td>{unexpected}</td></tr>".format(
            pdf_id=html.escape(row["pdf_id"][:16]),
            status=html.escape(row["status"]),
            records=row["records_total"],
            evaluated=row["records_evaluated"],
            expected=row["expected_cells"],
            accepted=row["accepted_expected_cells"],
            accuracy=(
                f"{row['expected_cell_accuracy']:.2%}"
                if row["expected_cell_accuracy"] is not None
                else "—"
            ),
            errors=row["reported_error_diffs"],
            inconsistencies=row["reported_inconsistency_diffs"],
            unexpected=row["unexpected_pdf_cells"],
        )
        for row in summary["unique_pdf_level"]["pdfs"]
    )
    accuracy = summary["expected_cell_accuracy"]
    accuracy_text = f"{accuracy:.2%}" if accuracy is not None else "—"
    pipeline_rate = summary["pipeline_cell_success_rate"]
    pipeline_rate_text = f"{pipeline_rate:.2%}" if pipeline_rate is not None else "—"
    pdf_macro_accuracy = summary["unique_pdf_level"]["macro_expected_cell_accuracy"]
    pdf_macro_accuracy_text = f"{pdf_macro_accuracy:.2%}" if pdf_macro_accuracy is not None else "—"
    human_review = _human_review_html(run)
    body = f"""
<h1>EPD extraction benchmark — {html.escape(run.run_id)}</h1>
<p>Extractor {html.escape(run.extractor_version)} ·
profile mode {html.escape(run.profile_mode)} · OCR {html.escape(run.ocr)}</p>
<div class="metric"><strong>{summary["records_evaluated"]}</strong><br>records evaluated</div>
<div class="metric"><strong>{summary["documents_evaluated"]}</strong><br>unique PDFs evaluated</div>
<div class="metric"><strong>{summary["records_with_errors"]}</strong><br>records with extraction errors</div>
<div class="metric"><strong>{summary["records_with_inconsistencies"]}</strong><br>records with unverified PDF/database differences</div>
<div class="metric"><strong>{summary["numeric_inconsistencies"]}</strong><br>unverified numeric differences</div>
<div class="metric"><strong>{summary["records_with_revision_mismatches"]}</strong><br>record/PDF revision mismatches</div>
<div class="metric"><strong>{summary["expected_cells"]}</strong><br>expected cells</div>
<div class="metric"><strong>{pipeline_rate_text}</strong><br>automated cell agreement</div>
<div class="metric"><strong>{accuracy_text}</strong><br>PDF/database agreement</div>
<div class="metric"><strong>{pdf_macro_accuracy_text}</strong><br>unique-PDF macro agreement</div>
<div class="metric"><strong>{summary["publication_unknown_cells"]}</strong><br>cells with unknown publication</div>
<div class="metric"><strong>{summary["uncertain_ocr_cells"]}</strong><br>cells with uncertain OCR</div>
<p>LLM adjudication outcomes: {html.escape(json.dumps(summary["adjudication_outcomes"]))}</p>
<div class="metric"><strong>{summary["unexpected_pdf_cells"]}</strong><br>informational PDF-only cells</div>
<p>Tolerance: absolute {html.escape(str(run.tolerance.absolute))},
relative {html.escape(str(run.tolerance.relative))} ({html.escape(_percentage(run.tolerance.relative))}),
PDF rounding {run.tolerance.use_pdf_rounding}.</p>
<p><a href="summary.json">Summary JSON</a> ·
<a href="diffs.csv">All diffs CSV</a> ·
<a href="report.md">Markdown report</a></p>
<p>Numeric differences are unverified: they may reflect extraction errors, source discrepancies, or revision differences. Agreement is not verified extraction accuracy. Assess extraction and source agreement independently below.</p>
<h2>Records</h2><table><thead><tr><th>Record</th><th>Status</th>
<th>Expected cells</th><th>Extraction errors</th><th>Unverified differences</th><th>Ambiguous</th><th>Failure</th></tr></thead>
<tbody>{"".join(record_rows)}</tbody></table>
<h2>Unique PDFs</h2><table><thead><tr><th>PDF</th><th>Status</th><th>Records</th>
<th>Evaluated</th><th>Expected cells</th><th>Accepted</th><th>Agreement</th>
<th>Extraction errors</th><th>Unverified differences</th><th>PDF-only cells</th></tr></thead><tbody>{unique_pdf_rows}</tbody></table>
<h2>Indicators</h2><table><thead><tr><th>Indicator</th><th>Diffs</th>
<th>Accepted</th><th>Extraction errors</th><th>Unverified differences</th></tr></thead><tbody>{indicator_rows}</tbody></table>
{human_review}
"""
    (reports_dir / "report.html").write_text(
        _page(f"EPD benchmark {run.run_id}", body), encoding="utf-8"
    )
    pdf_markdown_rows = "\n".join(
        "| `{pdf_id}` | {status} | {records} | {evaluated} | {accuracy} | {errors} | {inconsistencies} | {unexpected} |".format(
            pdf_id=row["pdf_id"][:16],
            status=row["status"],
            records=row["records_total"],
            evaluated=row["records_evaluated"],
            accuracy=(
                f"{row['expected_cell_accuracy']:.2%}"
                if row["expected_cell_accuracy"] is not None
                else "—"
            ),
            errors=row["reported_error_diffs"],
            inconsistencies=row["reported_inconsistency_diffs"],
            unexpected=row["unexpected_pdf_cells"],
        )
        for row in summary["unique_pdf_level"]["pdfs"]
    )
    markdown = f"""# EPD extraction benchmark: {run.run_id}

- Records evaluated: {summary["records_evaluated"]} / {summary["records_total"]}
- Unique PDFs evaluated: {summary["documents_evaluated"]} / {summary["documents_total"]}
- Record alignment failures: {summary["records_alignment_failed"]}
- Unique PDFs with alignment failures: {summary["documents_alignment_failed"]}
- Records with extraction errors: {summary["records_with_errors"]} / {summary["records_evaluated"]}
- Records with unverified PDF/database differences: {summary["records_with_inconsistencies"]} / {summary["records_evaluated"]}
- Unverified numeric differences: {summary["numeric_inconsistencies"]}
- Record/PDF revision mismatches: {summary["records_with_revision_mismatches"]}
- Records with ambiguous alignments: {summary["records_with_ambiguities"]}
- Detailed cells represented by aggregate comparisons: {summary["cells_represented_by_aggregate"]}
- Expected cells with unknown publication: {summary["publication_unknown_cells"]}
- Cells with uncertain OCR: {summary["uncertain_ocr_cells"]}
- LLM adjudication outcomes: `{summary["adjudication_outcomes"]}`
- Expected cells explicitly not published in PDFs: {summary["not_published_expected_cells"]}
- PDF-rounding ambiguous cells: {summary["rounding_ambiguous_cells"]}
- Informational PDF-only cells: {summary["unexpected_pdf_cells"]}
- Accepted expected cells: {summary["accepted_expected_cells"]} / {summary["expected_cells"]}
- Automatically agreeing expected cells: {summary["pipeline_successful_expected_cells"]} / {summary["expected_cells"]}
- Automated cell agreement rate: {pipeline_rate_text}
- Record-weighted PDF/database agreement: {accuracy_text}
- Unique-PDF macro expected-cell agreement: {pdf_macro_accuracy_text}
- Absolute tolerance: `{run.tolerance.absolute}`
- Relative tolerance: `{run.tolerance.relative}`
- PDF rounding tolerance enabled: `{run.tolerance.use_pdf_rounding}`

## Unique PDFs

| PDF | Status | Records | Evaluated | Agreement | Extraction errors | Unverified differences | PDF-only cells |
|---|---:|---:|---:|---:|---:|---:|---:|
{pdf_markdown_rows}

See [the interactive HTML report](report.html) and [all cell diffs](diffs.csv).
"""
    (reports_dir / "report.md").write_text(markdown, encoding="utf-8")
    if run.evaluation_mode == "oracle_header_map":
        banner = (
            "<div class='warning'><strong>ORACLE DIAGNOSTIC</strong>: "
            "manually supplied product identity; not automated performance.</div>"
        )
        for path in [reports_dir / "report.html", *records_dir.glob("*.html")]:
            content = path.read_text(encoding="utf-8")
            path.write_text(content.replace("<body>", "<body>" + banner, 1), encoding="utf-8")
        markdown = reports_dir / "report.md"
        markdown.write_text(
            "# ORACLE DIAGNOSTIC — not automated performance\n\n"
            + markdown.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    return summary
