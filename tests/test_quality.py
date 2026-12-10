from dataclasses import fields
from types import SimpleNamespace as NS

from epd_extractor.fallbacks import DocumentFallbackRequest
from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.models import (
    IndicatorResult,
    IndicatorSuggestion,
    ModuleValue,
    UnmatchedIndicator,
)
from epd_extractor.pipeline import (
    _merge_novel_results,
    _page_product_context,
    _recovery_aliases,
    extract_epd,
)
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
    assert "SM" in assessment.missing_catalog_indicators
    assert assessment.fallback_reasons == ("incomplete_impact_profile",)


def test_quality_reports_repaired_table_alignment():
    repaired = _result("FW", 3.23)
    repaired.alignment_repaired = True

    assessment = assess_extraction_quality([repaired], IndicatorRegistry("en15804-a2-ef30"), [])

    issue = next(item for item in assessment.issues if item.code == "repaired_table_alignment")
    assert issue.severity == "info"
    assert issue.indicator_codes == ["FW"]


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

    unmatched = find_unmatched_indicators_in_table(table, 2, IndicatorRegistry("en15804-a2-ef30"))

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


def test_page_context_extracts_variant_identity_without_language_specific_product_word():
    markdown = """
Environmental Product Declaration
## PRESTAZIONI AMBIENTALI - R37C3D31S4XC3/XC2/XC1
| INDICATORI | UNITÀ | A1 |
"""

    assert _page_product_context(markdown) == "R37C3D31S4XC3/XC2/XC1"


def test_page_context_abstains_between_equally_strong_product_headings():
    markdown = """
## Environmental performance - ALPHA42
## Environmental performance - BETA42
"""

    assert _page_product_context(markdown) is None


def test_recovery_reranking_enforces_unit_compatibility():
    registry = IndicatorRegistry("en15804-a2-ef30")
    unmatched = UnmatchedIndicator(
        raw_label="secondary resource",
        raw_unit="kg",
        page_no=1,
        candidates=[
            IndicatorSuggestion(code="PERE", name="renewable energy", score=0.95),
            IndicatorSuggestion(code="SM", name="secondary material", score=0.90),
        ],
    )

    aliases = _recovery_aliases([unmatched], ("PERE", "SM"), registry)

    assert aliases == {"secondary resource": "SM"}


def test_partial_structured_results_trigger_safe_incomplete_table_recovery(monkeypatch, tmp_path):
    initial = [_result("GWP-total", 10.0)]
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS())
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown",
        lambda document: {1: "GWP-total environmental results"},
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline._extract_document_results",
        lambda document, pages, registry, include_fallback, resolution=None: initial,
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
    assert extraction.diagnostics.fallback_attempted is True
    assert extraction.diagnostics.fallback_names == ["suggested_table_recovery"]
    assert extraction.diagnostics.fallback_reasons == ["incomplete_impact_profile"]
    assert extraction.diagnostics.fallback_added_results == 0


def test_publication_scan_recognizes_additional_impact_aliases():
    registry = IndicatorRegistry("en15804-a2-ef30")

    mentions = registry.find_mentions(
        "Particulate matter emission\nHuman toxicity cancer effects\nLand Use"
    )

    assert {"PM", "HTP-c", "SQP"} <= mentions


def test_empty_results_trigger_document_only_targeted_ocr(monkeypatch, tmp_path):
    recovered = [_result("AP", 2.0)]
    calls: list[tuple[str, str]] = []

    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS())
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown", lambda document: {1: "results"}
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline._extract_document_results",
        lambda document, pages, registry, include_fallback, resolution=None: [],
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
        "auto_profile",
        "source_pdf",
        "catalog_profile",
        "page_markdown",
        "current_results",
        "unmatched_indicators",
        "missing_indicator_codes",
    }


def test_auto_profile_is_reconsidered_after_ocr(monkeypatch, tmp_path):
    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS())
    monkeypatch.setattr("epd_extractor.pipeline.export_pages_markdown", lambda doc: {1: "GWP"})
    monkeypatch.setattr("epd_extractor.pipeline._extract_document_results", lambda *args: [])
    monkeypatch.setattr(
        "epd_extractor.pipeline.find_unmatched_indicators_in_document", lambda *args: []
    )

    def fake_ocr(source, registry, **kwargs):
        assert registry.profile == "en15804-a1"
        assert kwargs["auto_profile"] is True
        return SplitTableOcrOutcome(
            results=[_result("GWP-total", 2.0)],
            unmatched_indicators=[],
            warnings=[],
            resolved_profile="en15804-a2-ef30",
            profile_text="GWP,t GWP,f GWP,b",
        )

    monkeypatch.setattr("epd_extractor.fallbacks.extract_split_table_ocr_detailed", fake_ocr)
    source = tmp_path / "ocr.pdf"
    source.touch()
    output = extract_epd(source, profile="auto", ocr="auto")
    assert output.detected_profile == "en15804-a2"
    assert output.catalog_profile == "en15804-a2-ef30"
    assert output.results[0].indicator.code == "GWP-total"
    assert any("OCR" in item for item in output.profile_evidence)
