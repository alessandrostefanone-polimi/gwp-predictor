from dataclasses import fields
from types import SimpleNamespace as NS

from epd_extractor.fallbacks import DocumentFallbackRequest
from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.models import IndicatorResult, ModuleValue
from epd_extractor.pipeline import _merge_novel_results, extract_epd
from epd_extractor.quality import assess_extraction_quality
from epd_extractor.split_table_ocr import SplitTableOcrOutcome
from epd_extractor.table_extractor import find_unmatched_indicators_in_table


def _result(code: str, value: float, *, product: str | None = None) -> IndicatorResult:
    registry = IndicatorRegistry("en15804-a2-ef30")
    definition = next(item for item in registry.definitions if item.code == code)
    return IndicatorResult(
        indicator=definition,
        raw_label=code,
        raw_unit=definition.unit,
        values=[
            ModuleValue(
                module="A1-A3",
                product=product,
                value=value,
                raw_value=str(value),
            )
        ],
        page_no=3,
        table_index=0,
        orientation="row",
        source="table",
        confidence=0.9,
    )


def _cell(text: str, row: int, col: int, *, header: bool = False) -> NS:
    return NS(
        text=text,
        start_row_offset_idx=row,
        end_row_offset_idx=row + 1,
        start_col_offset_idx=col,
        end_col_offset_idx=col + 1,
        column_header=header,
    )


def test_quality_flags_incomplete_profile_without_external_ground_truth():
    registry = IndicatorRegistry("en15804-a2-ef30")
    assessment = assess_extraction_quality([_result("GWP-total", 1.0)], registry, [])

    assert assessment.expected_impact_indicator_count == 19
    assert "AP" in assessment.missing_impact_indicators
    assert assessment.fallback_reasons == ("incomplete_impact_profile",)


def test_collects_likely_ocr_corruption_as_unmatched_indicator():
    rows = [
        ["Parameter", "Unit", "A1-A3"],
        ["ETP-fvv", "CTUe", "12.3"],
    ]
    cells = [
        _cell(value, row_idx, col_idx, header=row_idx == 0)
        for row_idx, row in enumerate(rows)
        for col_idx, value in enumerate(row)
    ]
    table = NS(data=NS(table_cells=cells, num_rows=2, num_cols=3), prov=[NS(page_no=4)])

    unmatched = find_unmatched_indicators_in_table(
        table, 2, IndicatorRegistry("en15804-a2-ef30")
    )

    assert len(unmatched) == 1
    assert unmatched[0].raw_label == "ETP-fvv"
    assert unmatched[0].raw_unit == "CTUe"
    assert unmatched[0].candidates[0].code == "ETP-fw"


def test_fallback_merge_keeps_existing_cell_and_adds_new_indicator():
    existing = [_result("GWP-total", 10.0, product="Product A")]
    candidates = [
        _result("GWP-total", 99.0, product="Product A"),
        _result("AP", 2.0, product="Product A"),
    ]

    merged, added = _merge_novel_results(existing, candidates)

    assert added == 1
    assert {result.indicator.code for result in merged} == {"GWP-total", "AP"}
    gwp = next(result for result in merged if result.indicator.code == "GWP-total")
    assert gwp.values[0].value == 10.0


def test_partial_structured_results_do_not_trigger_specialized_split_ocr(
    monkeypatch, tmp_path
):
    initial = [_result("GWP-total", 10.0)]
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS())
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown",
        lambda document: {1: "GWP-total environmental results"},
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline._extract_document_results",
        lambda document, pages, registry, include_fallback: initial,
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline.find_unmatched_indicators_in_document",
        lambda document, registry: [],
    )

    def fake_ocr(source, registry):
        calls.append((str(source), registry.profile))
        return SplitTableOcrOutcome(
            results=[_result("AP", 2.0)],
            unmatched_indicators=[],
            warnings=["targeted OCR test"],
        )

    monkeypatch.setattr("epd_extractor.fallbacks.extract_split_table_ocr_detailed", fake_ocr)
    pdf_path = tmp_path / "input.pdf"
    pdf_path.touch()

    extraction = extract_epd(pdf_path, profile="en15804-a2-ef30", ocr="auto")

    assert calls == []
    assert {result.indicator.code for result in extraction.results} == {"GWP-total"}
    assert extraction.diagnostics.fallback_attempted is False
    assert extraction.diagnostics.fallback_reasons == ["incomplete_impact_profile"]
    assert extraction.diagnostics.fallback_added_results == 0


def test_empty_results_trigger_document_only_targeted_ocr(monkeypatch, tmp_path):
    recovered = [_result("AP", 2.0)]
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS())
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown", lambda document: {1: "results"}
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline._extract_document_results",
        lambda document, pages, registry, include_fallback: [],
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline.find_unmatched_indicators_in_document",
        lambda document, registry: [],
    )

    def fake_ocr(source, registry):
        calls.append((str(source), registry.profile))
        return SplitTableOcrOutcome(
            results=recovered,
            unmatched_indicators=[],
            warnings=["targeted OCR test"],
        )

    monkeypatch.setattr("epd_extractor.fallbacks.extract_split_table_ocr_detailed", fake_ocr)
    pdf_path = tmp_path / "input.pdf"
    pdf_path.touch()

    extraction = extract_epd(pdf_path, profile="en15804-a2-ef30", ocr="auto")

    assert calls == [(str(pdf_path.resolve()), "en15804-a2-ef30")]
    assert {result.indicator.code for result in extraction.results} == {"AP"}
    assert extraction.diagnostics.fallback_attempted is True
    assert extraction.diagnostics.fallback_reasons == ["no_results"]
    assert extraction.diagnostics.fallback_added_results == 1


def test_fallback_contract_contains_document_context_only():
    field_names = {item.name for item in fields(DocumentFallbackRequest)}

    assert field_names == {
        "source_pdf",
        "catalog_profile",
        "page_markdown",
        "current_results",
        "unmatched_indicators",
        "missing_indicator_codes",
    }
