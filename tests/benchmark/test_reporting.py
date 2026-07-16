from datetime import datetime, timezone
from decimal import Decimal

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

    assert summary["records_with_errors"] == 1
    assert (tmp_path / "reports" / "report.html").exists()
    assert (tmp_path / "reports" / "summary.json").exists()
    assert (tmp_path / "reports" / "diffs.csv").exists()
    aggregate = (tmp_path / "reports" / "report.html").read_text(encoding="utf-8")
    assert 'id="human-review"' in aggregate
    assert "review-verdict" in aggregate
    assert "Export review JSON" in aggregate
    assert "human expected-cell accuracy" in aggregate
    assert "localStorage" in aggregate
    assert "fixture-run-human-review.json" not in aggregate
    detail = tmp_path / "reports" / "records" / "record-1.html"
    assert "status-filter" in detail.read_text(encoding="utf-8")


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
