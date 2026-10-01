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


def test_pdf_zero_is_reported_as_rounding_ambiguous_for_a_tiny_database_value():
    evaluation = compare_extraction(
        _record(),
        [_expected("0.002160000000")],
        _extraction("0.00", 0.0),
        ToleranceConfig(),
    )

    diff = evaluation.diffs[0]
    assert diff.status == "rounding_ambiguous"
    assert diff.applied_tolerance == Decimal("0.005")
    assert diff.message == (
        "The PDF's displayed precision cannot distinguish this value from zero."
    )
    assert evaluation.error_count == 0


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
    assert rejected.error_count == 0
    assert rejected.inconsistency_count == 1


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


def test_unrecognized_indicator_publication_remains_unknown():
    extraction = _extraction("1", 1, module="A1")
    extraction.published_indicator_codes = ["GWP-total"]
    expected = _expected("2", module="A2").model_copy(
        update={
            "indicator_code": "HTP-c",
            "indicator_uuid": "htp-c",
            "raw_indicator": "HTP-c",
        }
    )

    evaluation = compare_extraction(_record(), [expected], extraction, ToleranceConfig())

    expected_diff = next(diff for diff in evaluation.diffs if diff.expected_status is not None)
    assert expected_diff.status == "publication_unknown"
    assert evaluation.error_count == 0


def test_unexpected_pdf_cells_are_informational_not_errors():
    evaluation = compare_extraction(
        _record(), [_expected("1", module="A2")], _extraction("1", 1), ToleranceConfig()
    )

    assert any(diff.status == "unexpected_extraction" for diff in evaluation.diffs)
    assert evaluation.error_count == 1


def test_selects_product_by_label_before_comparing_values():
    selected = _extraction("10", 10, product="FS17QOR16H1R16 10X2X0,5")
    other = _extraction("20", 20, product="FS17QOR16H1R16 20X2X0,5")
    selected.results.extend(other.results)
    record = _record().model_copy(update={"name": "0.6/1 kV cable type FS17QOR16H1R16 10X2X0,5"})

    evaluation = compare_extraction(record, [_expected("10")], selected, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].status == "match_exact"
    assert evaluation.diffs[0].product == "FS17QOR16H1R16 10X2X0,5"
    assert evaluation.diffs[0].candidate_count == 1


def test_product_alignment_uses_full_variant_signature():
    extraction = _extraction("10", 10, product="Cavo FS17QR16H1R16NR16 2X2X 0,5")
    extraction.results.extend(_extraction("20", 20, product="Cavo FS17QOR16H1R16 20X2X0,5").results)
    record = _record().model_copy(update={"name": "Cable type FS17QOR16H1R16 2X2X 0,5"})

    evaluation = compare_extraction(record, [_expected("10")], extraction, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].product == "Cavo FS17QR16H1R16NR16 2X2X 0,5"


def test_product_alignment_uses_non_numeric_pdf_filename_evidence():
    extraction = _extraction("10", 10, product="TRINO (VC) PRONTAPRESA")
    extraction.results.extend(
        _extraction("20", 20, product="PERFORMANCE AMBIENTALI (SR03) BASE NEXT").results
    )
    record = _record().model_copy(
        update={
            "name": "1 Base Prontapresa",
            "pdf_url": "https://example.test/Buzzi-Unicem_EPD1120_Trino_leganti.pdf",
        }
    )

    evaluation = compare_extraction(record, [_expected("10")], extraction, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].product == "TRINO (VC) PRONTAPRESA"
    assert evaluation.product_alignment is not None
    assert evaluation.product_alignment.method == "deterministic"
    assert evaluation.product_alignment.candidates[0].evidence


def test_primary_record_identity_outranks_description_listing_all_products():
    target = _extraction("10", 10, product="R37C3D31S4XC3/XC2/XC1")
    target.results.extend(_extraction("20", 20, product="R15C3D31S2X0").results)
    record = _record().model_copy(
        update={
            "name": "Multibeton R37C3D31S4XC3XC2XC1",
            "reference_product": "Multibeton R37C3D31S4XC3XC2XC1",
            "product_names": ["Available mixtures include R37C3D31S4XC3/XC2/XC1 and R15C3D31S2X0."],
        }
    )

    evaluation = compare_extraction(record, [_expected("10")], target, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.product_alignment is not None
    assert evaluation.product_alignment.selected_product == "R37C3D31S4XC3/XC2/XC1"
    assert evaluation.diffs[0].status == "match_exact"


def test_value_free_product_adjudicator_can_resolve_deterministic_abstention():
    extraction = _extraction("10", 10, product="Fixture Alpha")
    extraction.results.extend(_extraction("20", 20, product="Fixture Beta").results)
    observed = []

    def adjudicate(record, candidates):
        observed.extend(candidates)
        return next(item.context_id for item in candidates if item.product == "Fixture Alpha")

    evaluation = compare_extraction(
        _record().model_copy(update={"name": "Fixture"}),
        [_expected("10")],
        extraction,
        ToleranceConfig(),
        product_adjudicator=adjudicate,
    )

    assert evaluation.status == "evaluated"
    assert evaluation.product_alignment is not None
    assert evaluation.product_alignment.method == "adjudicated"
    assert evaluation.product_alignment.selected_product == "Fixture Alpha"
    assert observed
    assert "value" not in type(observed[0]).model_fields


def test_single_matching_context_filters_unlabeled_cells_instead_of_mixing_products():
    extraction = _extraction("10", 10, product="R37C3D31S4XC3/XC2/XC1")
    unlabeled = _extraction("999", 999)
    unlabeled.results[0].page_no = 8
    extraction.results.extend(unlabeled.results)
    record = _record().model_copy(update={"name": "Multibeton R37C3D31S4XC3XC2XC1"})

    evaluation = compare_extraction(record, [_expected("10")], extraction, ToleranceConfig())

    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].status == "match_exact"
    assert evaluation.diffs[0].candidate_count == 1
    assert evaluation.product_alignment is not None
    assert evaluation.product_alignment.method == "single"


def test_single_unrelated_context_is_not_accepted_only_because_it_is_detected():
    extraction = _extraction("10", 10, product="R15C3D31S2X0")
    unlabeled = _extraction("20", 20)
    unlabeled.results[0].page_no = 8
    extraction.results.extend(unlabeled.results)
    record = _record().model_copy(update={"name": "Multibeton R37C3D31S4XC3XC2XC1"})

    evaluation = compare_extraction(record, [_expected("20")], extraction, ToleranceConfig())

    assert evaluation.status == "alignment_failed"
    assert evaluation.diffs == []
    assert evaluation.product_alignment is not None
    assert evaluation.product_alignment.method == "failed"


def test_repeated_unlabeled_tables_require_product_segmentation():
    extraction = _extraction("10", 10)
    second = _extraction("20", 20)
    second.results[0].page_no = 8
    extraction.results.extend(second.results)

    evaluation = compare_extraction(_record(), [_expected("10")], extraction, ToleranceConfig())

    assert evaluation.status == "alignment_failed"
    assert "safely segment" in (evaluation.error or "")


def test_numeric_permutation_is_annotated_without_remapping_values():
    first = _extraction("2", 2)
    second_result = _extraction("1", 1).results[0]
    second_result.indicator = second_result.indicator.model_copy(
        update={"code": "AP", "uuid": "ap", "name": "Acidification potential (AP)"}
    )
    first.results.append(second_result)
    second_expected = _expected("2").model_copy(
        update={"indicator_code": "AP", "indicator_uuid": "ap", "raw_indicator": "AP"}
    )

    evaluation = compare_extraction(
        _record(), [_expected("1"), second_expected], first, ToleranceConfig()
    )

    assert evaluation.error_count == 0
    assert evaluation.inconsistency_count == 2
    assert {diff.inconsistency_kind for diff in evaluation.diffs} == {
        "possible_indicator_permutation"
    }
    assert {diff.related_indicator_code for diff in evaluation.diffs} == {
        "AP",
        "GWP-total",
    }
    assert {diff.extracted_value for diff in evaluation.diffs} == {Decimal("1"), Decimal("2")}


def test_does_not_use_expected_number_to_choose_an_ambiguous_candidate():
    extraction = _extraction("10", 10, confidence=0.70)
    preferred = _extraction("100", 100, confidence=0.99)
    extraction.results.extend(preferred.results)

    evaluation = compare_extraction(_record(), [_expected("10")], extraction, ToleranceConfig())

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


def test_llm_cannot_select_plant_stage_or_unknown_column_even_when_name_matches():
    for label in ["ROBILANTE(CN)", "Product stage", "Product column 7"]:
        extraction = _extraction("10", 10, product=label)
        calls = []

        def adjudicate(record, candidates):
            calls.append(candidates)
            return candidates[0].context_id

        evaluation = compare_extraction(
            _record().model_copy(update={"name": label}),
            [_expected("10")],
            extraction,
            ToleranceConfig(),
            product_adjudicator=adjudicate,
        )
        assert evaluation.status == "alignment_failed"
        assert not calls


def test_unrelated_llm_selection_is_rejected():
    calls = []

    def adjudicate(record, candidates):
        calls.append(candidates)
        return candidates[0].context_id

    evaluation = compare_extraction(
        _record(),
        [_expected("10")],
        _extraction("10", 10, product="Alpha"),
        ToleranceConfig(),
        product_adjudicator=adjudicate,
    )
    assert evaluation.status == "alignment_failed"
    assert not calls


def test_equal_names_with_distinct_context_ids_do_not_mix_values():
    extraction = _extraction("10", 10, product="Product Alpha")
    extraction.results[0].product_context_id = "physical-a"
    other = _extraction("20", 20, product="Product Alpha")
    other.results[0].product_context_id = "physical-b"
    extraction.results.extend(other.results)
    evaluation = compare_extraction(
        _record().model_copy(update={"name": "Product Alpha"}),
        [_expected("20")],
        extraction,
        ToleranceConfig(),
        product_adjudicator=lambda record, candidates: "physical-b",
    )
    assert evaluation.status == "evaluated"
    assert evaluation.diffs[0].extracted_value == Decimal("20")
    assert evaluation.diffs[0].candidate_count == 1
    assert evaluation.product_alignment.selected_context_id == "physical-b"


def test_legacy_equal_names_on_different_tables_abstain():
    extraction = _extraction("10", 10, product="Product Alpha")
    other = _extraction("20", 20, product="Product Alpha")
    other.results[0].table_index = 22
    extraction.results.extend(other.results)
    evaluation = compare_extraction(
        _record().model_copy(update={"name": "Product Alpha"}),
        [_expected("10")],
        extraction,
        ToleranceConfig(),
    )
    assert evaluation.status == "alignment_failed"


def test_llm_cannot_override_contradictory_dimensions():
    calls = []

    def adjudicate(record, candidates):
        calls.append(candidates)
        return candidates[0].context_id

    evaluation = compare_extraction(
        _record().model_copy(update={"name": "Cable FS17 10X2X0,5"}),
        [_expected("10")],
        _extraction("10", 10, product="Cable FS17 20X2X0,5"),
        ToleranceConfig(),
        product_adjudicator=adjudicate,
    )
    assert evaluation.status == "alignment_failed"
    assert not calls


def test_explicit_absence_is_distinct_from_unknown_publication():
    extraction = _extraction("1", 1)
    extraction.explicitly_absent_indicator_codes = ["HTP-c"]
    expected = _expected("2").model_copy(
        update={"indicator_code": "HTP-c", "indicator_uuid": "htp-c"}
    )
    evaluation = compare_extraction(_record(), [expected], extraction, ToleranceConfig())
    diff = next(d for d in evaluation.diffs if d.expected_status is not None)
    assert diff.status == "not_published"


def test_uncertain_numeric_ocr_is_never_reported_as_source_difference():
    from epd_extractor.models import OcrVerification

    extraction = _extraction("063", 63)
    extraction.results[0].values[0].ocr_verification = OcrVerification(
        original_text="063",
        original_confidence=0.98,
        readings=[],
        status="uncertain",
        selected_text=None,
        reason="Conflicting pixel rereads",
    )
    evaluation = compare_extraction(_record(), [_expected("0.93")], extraction, ToleranceConfig())
    assert evaluation.diffs[0].status == "uncertain_ocr"
    assert evaluation.diffs[0].ocr_verification.original_text == "063"
