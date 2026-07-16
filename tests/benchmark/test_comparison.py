from decimal import Decimal

from epd_benchmark.comparison import compare_extraction
from epd_benchmark.models import ExpectedValue, SourceRecord, ToleranceConfig
from epd_extractor.models import (
    DocumentExtraction,
    IndicatorDefinition,
    IndicatorResult,
    ModuleValue,
)


def _record():
    return SourceRecord(
        source="fixture",
        record_id="record-1",
        name="Fixture product",
        profile="en15804-a2-ef30",
        dataset_url="https://example.test/record-1",
        attribution="Test fixture",
    )


def _expected(value: str, module: str = "A1"):
    return ExpectedValue(
        indicator_code="GWP-total",
        indicator_uuid="6a37f984-a4b3-458a-a20a-64418c145fa2",
        raw_indicator="GWP-total",
        module=module,
        unit="kg CO2 eqv.",
        value=Decimal(value),
        raw_value=value,
    )


def _extraction(
    raw_value: str,
    value: float,
    module: str = "A1",
    *,
    product: str | None = None,
    confidence: float = 0.95,
):
    definition = IndicatorDefinition(
        code="GWP-total",
        uuid="6a37f984-a4b3-458a-a20a-64418c145fa2",
        version="04.00.016",
        name="Global Warming Potential - total (GWP-total)",
        unit="kg CO2 eqv.",
        unit_group_uuid="unit-group",
        profile="en15804-a2-ef30",
    )
    result = IndicatorResult(
        indicator=definition,
        raw_label="GWP-total",
        raw_unit="kg CO2 eq.",
        product=product,
        values=[ModuleValue(module=module, value=value, raw_value=raw_value)],
        page_no=7,
        table_index=2,
        orientation="column",
        source="table",
        confidence=confidence,
    )
    return DocumentExtraction(
        source_pdf="fixture.pdf",
        requested_profile="en15804-a2-ef30",
        detected_profile="en15804-a2-ef30",
        catalog_profile="en15804-a2-ef30",
        results=[result],
    )


def test_accepts_difference_implied_by_pdf_rounding():
    evaluation = compare_extraction(
        _record(),
        [_expected("1.23456")],
        _extraction("1.23", 1.23),
        ToleranceConfig(absolute=Decimal(0), relative=Decimal(0), use_pdf_rounding=True),
    )

    assert evaluation.diffs[0].status == "match_within_tolerance"
    assert evaluation.diffs[0].applied_tolerance == Decimal("0.005")
    assert evaluation.error_count == 0


def test_pdf_zero_does_not_match_a_nonzero_database_value_by_rounding():
    evaluation = compare_extraction(
        _record(),
        [_expected("0.002160000000")],
        _extraction("0.00", 0.0),
        ToleranceConfig(),
    )

    diff = evaluation.diffs[0]
    assert diff.status == "numeric_mismatch"
    assert diff.applied_tolerance == Decimal("0.000002160000000")
    assert diff.message == (
        "PDF rounding tolerance was not applied because the comparison crosses zero."
    )


def test_applies_relative_tolerance_and_reports_real_mismatches():
    accepted = compare_extraction(
        _record(),
        [_expected("100")],
        _extraction("100.05", 100.05),
        ToleranceConfig(absolute=Decimal(0), relative=Decimal("0.001"), use_pdf_rounding=False),
    )
    rejected = compare_extraction(
        _record(),
        [_expected("100")],
        _extraction("101", 101),
        ToleranceConfig(absolute=Decimal(0), relative=Decimal("0.001"), use_pdf_rounding=False),
    )

    assert accepted.diffs[0].status == "match_within_tolerance"
    assert rejected.diffs[0].status == "numeric_mismatch"
    assert rejected.error_count == 1


def test_reports_missing_expected_cells():
    evaluation = compare_extraction(
        _record(),
        [_expected("1", module="A2")],
        _extraction("1", 1, module="A1"),
        ToleranceConfig(),
    )

    statuses = {diff.status for diff in evaluation.diffs}
    assert "missing_extraction" in statuses
    assert "unexpected_extraction" in statuses


def test_selects_product_by_label_before_comparing_values():
    selected = _extraction("10", 10, product="FS17QOR16H1R16 10X2X0,5")
    other = _extraction("20", 20, product="FS17QOR16H1R16 20X2X0,5")
    selected.results.extend(other.results)
    record = _record().model_copy(
        update={"name": "0.6/1 kV cable type FS17QOR16H1R16 10X2X0,5"}
    )

    evaluation = compare_extraction(record, [_expected("10")], selected, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].status == "match_exact"
    assert evaluation.diffs[0].product == "FS17QOR16H1R16 10X2X0,5"
    assert evaluation.diffs[0].candidate_count == 1


def test_product_alignment_uses_full_variant_signature():
    extraction = _extraction("10", 10, product="Cavo FS17QR16H1R16NR16 2X2X 0,5")
    extraction.results.extend(
        _extraction("20", 20, product="Cavo FS17QOR16H1R16 20X2X0,5").results
    )
    record = _record().model_copy(
        update={"name": "Cable type FS17QOR16H1R16 2X2X 0,5"}
    )

    evaluation = compare_extraction(record, [_expected("10")], extraction, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].product == "Cavo FS17QR16H1R16NR16 2X2X 0,5"


def test_does_not_use_expected_number_to_choose_an_ambiguous_candidate():
    extraction = _extraction("10", 10, confidence=0.70)
    preferred = _extraction("100", 100, confidence=0.99)
    extraction.results.extend(preferred.results)

    evaluation = compare_extraction(
        _record(), [_expected("10")], extraction, ToleranceConfig()
    )

    diff = next(diff for diff in evaluation.diffs if diff.expected_status is not None)
    assert diff.status == "numeric_mismatch"
    assert diff.extracted_value == Decimal("100")
    assert diff.alignment_ambiguous


def test_aggregates_detailed_database_modules_for_aggregate_pdf_value():
    extraction = _extraction("6", 6, module="A1-A3")
    expected = [
        _expected("1", module="A1"),
        _expected("2", module="A2"),
        _expected("3", module="A3"),
    ]

    evaluation = compare_extraction(_record(), expected, extraction, ToleranceConfig())

    assert evaluation.expected_count == 1
    assert sum(diff.status == "represented_by_aggregate" for diff in evaluation.diffs) == 3
    aggregate = next(diff for diff in evaluation.diffs if diff.module == "A1-A3")
    assert aggregate.status == "match_exact"


def test_aggregates_detailed_pdf_modules_for_aggregate_database_value():
    extraction = _extraction("1", 1, module="A1")
    extraction.results.extend(_extraction("2", 2, module="A2").results)
    extraction.results.extend(_extraction("3", 3, module="A3").results)

    evaluation = compare_extraction(
        _record(), [_expected("6", module="A1-A3")], extraction, ToleranceConfig()
    )

    aggregate = next(diff for diff in evaluation.diffs if diff.module == "A1-A3")
    assert aggregate.status == "match_exact"
    assert aggregate.comparison_basis == "sum(A1, A2, A3)"
    assert not any(diff.status == "unexpected_extraction" for diff in evaluation.diffs)
