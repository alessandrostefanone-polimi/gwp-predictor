from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from epd_benchmark.comparison import compare_extraction
from epd_benchmark.models import EvaluationRun, ToleranceConfig
from epd_benchmark.reporting import generate_report, summarize

from .test_comparison import _expected, _extraction, _record


def test_generates_machine_readable_and_filterable_reports(tmp_path):
    tolerance = ToleranceConfig(relative=Decimal("0.001"))
    evaluation = compare_extraction(
        _record(), [_expected("100")], _extraction("101", 101), tolerance
    )
    evaluation.extraction = None
    run = EvaluationRun(
        run_id="fixture-run",
        created_at=datetime.now(timezone.utc),
        source_manifest="manifest.json",
        extractor_version="test",
        profile_mode="source",
        ocr="off",
        tolerance=tolerance,
        records=[evaluation],
    )

    summary = generate_report(run, tmp_path)

    assert summary["records_with_errors"] == 0
    assert summary["records_with_inconsistencies"] == 1
    assert summary["numeric_inconsistencies"] == 1
    assert summary["pipeline_cell_success_rate"] == 0.0
    assert summary["numeric_differences_unverified"] == 1
    assert summary["expected_cell_accuracy"] == 0.0
    assert (tmp_path / "reports" / "report.html").exists()
    assert (tmp_path / "reports" / "summary.json").exists()
    assert (tmp_path / "reports" / "diffs.csv").exists()
    aggregate = (tmp_path / "reports" / "report.html").read_text(encoding="utf-8")
    assert 'id="human-review"' in aggregate
    assert "review-verdict" in aggregate
    assert "review-source" in aggregate
    assert "source_verdict" in aggregate
    assert "confirmed_source_discrepancies" in aggregate
    assert (
        "extraction accuracy requires human review"
        in (tmp_path / "reports" / "summary.json").read_text()
    )
    assert "Export review JSON" in aggregate
    assert "human expected-cell accuracy" in aggregate
    assert "localStorage" in aggregate
    assert "fixture-run-human-review.json" not in aggregate
    assert "Percentage error" in aggregate
    assert "1.00%" in aggregate
    detail = tmp_path / "reports" / "records" / "record-1.html"
    detail_html = detail.read_text(encoding="utf-8")
    assert "status-filter" in detail_html
    assert "Percentage error" in detail_html
    assert "1.00%" in detail_html


def test_aggregate_components_are_visible_but_not_in_accuracy_denominator():
    extraction = _extraction("6", 6, module="A1-A3")
    evaluation = compare_extraction(
        _record(),
        [
            _expected("1", module="A1"),
            _expected("2", module="A2"),
            _expected("3", module="A3"),
        ],
        extraction,
        ToleranceConfig(),
    )
    run = EvaluationRun(
        run_id="aggregate-run",
        created_at=datetime.now(timezone.utc),
        source_manifest="manifest.json",
        extractor_version="test",
        profile_mode="source",
        ocr="off",
        tolerance=ToleranceConfig(),
        records=[evaluation],
    )

    summary = summarize(run)

    assert summary["expected_cells"] == 1
    assert summary["accepted_expected_cells"] == 1
    assert summary["cells_represented_by_aggregate"] == 3


def test_reports_record_and_unique_pdf_metrics_separately():
    first = compare_extraction(_record(), [_expected("1")], _extraction("1", 1), ToleranceConfig())
    second = compare_extraction(
        _record().model_copy(update={"record_id": "record-2", "name": "Second product"}),
        [_expected("1")],
        _extraction("2", 2),
        ToleranceConfig(),
    )
    first.pdf_sha256 = second.pdf_sha256 = "shared-pdf-hash"
    run = EvaluationRun(
        run_id="unique-pdf-run",
        created_at=datetime.now(timezone.utc),
        source_manifest="manifest.json",
        extractor_version="test",
        profile_mode="source",
        ocr="off",
        tolerance=ToleranceConfig(),
        records=[first, second],
    )

    summary = summarize(run)

    assert summary["records_total"] == 2
    assert summary["documents_total"] == 1
    assert summary["record_level"]["expected_cell_accuracy"] == 0.5
    assert summary["unique_pdf_level"]["macro_expected_cell_accuracy"] == 0.5
    assert summary["unique_pdf_level"]["pdfs"][0]["records_total"] == 2


def test_unknown_publication_stays_in_denominator():
    extraction = _extraction("1", 1)
    extraction.published_indicator_codes = ["GWP-total"]
    absent = _expected("2", module="A2").model_copy(
        update={
            "indicator_code": "SQP",
            "indicator_uuid": "sqp",
            "raw_indicator": "SQP",
        }
    )
    evaluation = compare_extraction(_record(), [absent], extraction, ToleranceConfig())
    run = EvaluationRun(
        run_id="non-comparable-run",
        created_at=datetime.now(timezone.utc),
        source_manifest="manifest.json",
        extractor_version="test",
        profile_mode="source",
        ocr="off",
        tolerance=ToleranceConfig(),
        records=[evaluation],
    )

    summary = summarize(run)

    assert summary["expected_cells"] == 1
    assert summary["not_published_expected_cells"] == 0
    assert summary["publication_unknown_cells"] == 1
    assert summary["unexpected_pdf_cells"] == 1
    assert summary["reported_error_diffs"] == 0
    assert summary["records_with_errors"] == 0


def test_review_javascript_counts_source_and_extraction_independently(tmp_path):
    import json
    import shutil
    import subprocess

    import pytest

    from epd_benchmark import reporting

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to execute report JavaScript")
    text = Path(reporting.__file__).read_text(encoding="utf-8")
    function = text.split("  function calculateMetrics() {", 1)[1].split(
        "  function updateMetrics()", 1
    )[0]
    script = (
        """
    const rows = [
      {dataset: {reviewKey:'a', verdict:'correct_extraction',hasExpected:'1',hasExtraction:'1'}},
      {dataset: {reviewKey:'b', verdict:'extraction_error',hasExpected:'1',hasExtraction:'1'}},
      {dataset: {reviewKey:'c', verdict:'',hasExpected:'1',hasExtraction:'1'}}
    ];
    const state = {annotations: {a: {source_verdict:'confirmed_discrepancy'}, c: {source_verdict:'uncertain'}}};
    const exclusionVerdicts = new Set(['source_discrepancy', 'not_comparable']);
    """
        + "function calculateMetrics() {"
        + function
        + "console.log(JSON.stringify(calculateMetrics()));"
    )
    result = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    metrics = json.loads(result.stdout)
    assert metrics["comparable"] == 2
    assert metrics["correct"] == 1
    assert metrics["accuracy"] == 0.5
    assert metrics["excluded"] == 0
    assert metrics["source_reviewed"] == 2
    assert metrics["confirmed_source_discrepancies"] == 1
