from types import SimpleNamespace as NS

import pytest
from test_table_extractor import _cell, _table

from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.layout import build_table_layout, layout_fingerprint
from epd_extractor.models import DocumentExtraction
from epd_extractor.pipeline import _page_product_context
from epd_extractor.product_context import attach_context_ids, classify_context
from epd_extractor.split_table_ocr import _ocr_layout
from epd_extractor.table_extractor import extract_indicators_from_table


@pytest.mark.parametrize(
    "text,kind",
    [
        ("Product stage", "lifecycle_stage"),
        ("De-construction demolition", "lifecycle_stage"),
        ("Reuse-Recovery-Recycling potential", "lifecycle_stage"),
        ("Risultati per Unità Dichiarata", "section_title"),
        ("ROBILANTE(CN)", "plant"),
        ("PERFORMANCEAMBIENTALI-DETTAGLIOPRODOTTI", "section_title"),
        ("Product column 7", "unknown"),
        ("NEXT BINDER SL05 HI", "product"),
        ("TRINO (VC) PRONTAPRESA", "product"),
    ],
)
def test_non_product_headings_never_become_product_candidates(text, kind):
    assert classify_context(text, product_position=True) == kind


def test_product_stage_does_not_filter_away_end_of_life_values():
    table = _table(
        [
            ["", "", "Product stage", "Product stage", "Disposal"],
            ["Parameter", "Unit", "A1", "A1-A3", "C4"],
            ["GWP", "kg CO2 eq", "10", "20", "3"],
        ],
        header_rows=(0, 1),
    )
    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a1"))
    assert [v.module for v in results[0].values] == ["A1", "A1-A3", "C4"]
    assert all(v.product is None for v in results[0].values)
    assert _page_product_context("# Product stage\nROBILANTE(CN)") is None
    contexts = attach_context_ids(results, [build_table_layout(table, 0)])
    assert any(c.label == "Product stage" and c.kind == "lifecycle_stage" for c in contexts)


def test_layout_retains_spans_original_cell_ids_and_source_coordinates():
    header = _cell("Product Alpha", 0, 2, header=True, col_span=2)
    header.bbox = NS(l=10, t=20, r=30, b=40, coord_origin="BOTTOMLEFT")
    table = NS(data=NS(table_cells=[header], num_rows=1, num_cols=4), prov=[NS(page_no=2)])
    layout = build_table_layout(table, 3)
    assert len(layout.cells) == 1
    columns = [s for s in layout.slots if s.axis == "column"]
    assert columns[2].header_cell_ids == columns[3].header_cell_ids == [layout.cells[0].cell_id]
    assert layout.cells[0].bbox == {"l": 10, "t": 20, "r": 30, "b": 40}
    assert layout.cells[0].coord_origin == "BOTTOMLEFT"
    old_ids = [s.slot_id for s in layout.slots]
    header.text = "Recovered product name"
    changed = build_table_layout(table, 3)
    assert old_ids == [s.slot_id for s in changed.slots]
    assert layout_fingerprint([layout]) != layout_fingerprint([changed])


def test_shared_product_header_links_modules_but_not_unrelated_tables():
    table = _table(
        [
            ["", "", "", ""],
            ["Parameter", "Unit", "A1", "A2"],
            ["GWP", "kg CO2 eq", "10", "20"],
        ],
        header_rows=(0, 1),
    )
    table.data.table_cells = [c for c in table.data.table_cells if c.start_row_offset_idx != 0]
    table.data.table_cells.append(_cell("Product Alpha", 0, 2, header=True, col_span=2))
    layouts = [build_table_layout(table, i) for i in (0, 1)]
    results = [
        r
        for i in (0, 1)
        for r in extract_indicators_from_table(table, i, IndicatorRegistry("en15804-a1"))
    ]
    contexts = attach_context_ids(results, layouts)
    a, b = results
    assert a.values[0].product_context_id == a.values[1].product_context_id
    assert a.values[0].product_context_id != b.values[0].product_context_id
    assert all(v.source_cell_ids and v.slot_id for r in results for v in r.values)
    assert len([c for c in contexts if c.kind == "product"]) == 2


def test_ocr_geometry_exposes_unreadable_product_columns():
    def box(x, y):
        return [(x - 5, y - 5), (x + 5, y - 5), (x + 5, y + 5), (x - 5, y + 5)]

    output = NS(
        boxes=[box(300, 50), box(300, 400), box(450, 400)],
        txts=["ROBILANTE(CN)", "949,54", "825,48"],
    )
    layout = _ocr_layout(output, [300, 450], 11)
    assert len(layout.slots) == 2
    assert layout.slots[1].slot_id == "page11:ocr0:column3"
    assert not layout.slots[1].header_cell_ids
    assert layout.cells[1].bbox["l"] == 147.5
    assert layout.cells[1].source == "ocr"


def test_legacy_extraction_json_remains_readable():
    old = DocumentExtraction(
        source_pdf="x.pdf",
        requested_profile="auto",
        detected_profile=None,
        catalog_profile="en15804-a1",
    )
    assert DocumentExtraction.model_validate_json(old.model_dump_json()).layouts == []


def test_split_ocr_results_reference_original_boxes(monkeypatch):
    import sys
    from pathlib import Path

    from epd_extractor import split_table_ocr

    def box(x, y):
        return [(x - 5, y - 5), (x + 5, y - 5), (x + 5, y + 5), (x - 5, y + 5)]

    items = [(350, 250, "Product Alpha"), (500, 250, "Product Beta")]
    for y, code in [(400, "GWP-total"), (450, "GWP-fossil"), (500, "AP")]:
        items.extend([(100, y, code), (350, y, "10"), (500, y, "20")])
    items.append((350, 700, ""))
    output = NS(boxes=[box(x, y) for x, y, _ in items], txts=[t for _, _, t in items])
    page = NS(render=lambda scale: NS(to_numpy=lambda: None))

    class Pdf:
        def __getitem__(self, index):
            return page

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "pypdfium2", NS(PdfDocument=lambda path: Pdf()))
    monkeypatch.setattr(split_table_ocr, "_candidate_pages", lambda pdf: [0])
    monkeypatch.setattr(split_table_ocr, "_ocr_engine", lambda: lambda image, **kwargs: output)
    outcome = split_table_ocr.extract_split_table_ocr_detailed(
        Path("fixture.pdf"), IndicatorRegistry("en15804-a2-ef30")
    )
    assert len(outcome.results) == 3
    cells = {c.cell_id: c for c in outcome.layouts[0].cells}
    slots = {s.slot_id for s in outcome.layouts[0].slots}
    for result in outcome.results:
        assert len(result.values) == 2
        for value in result.values:
            assert value.slot_id in slots
            assert cells[value.source_cell_ids[0]].text == value.raw_value


def test_pipeline_exports_geometry_hashes_and_ids(monkeypatch, tmp_path):
    import hashlib

    from epd_extractor.pipeline import extract_epd

    table = _table(
        [
            ["Parameter", "Unit", "Product Alpha", "Product Alpha"],
            ["", "", "A1", "A2"],
            ["GWP", "kg CO2 eq", "10", "20"],
        ],
        header_rows=(0, 1),
    )
    source = tmp_path / "fixture.pdf"
    source.write_bytes(b"%PDF-fixture")
    monkeypatch.setattr(
        "epd_extractor.pipeline.convert_pdf", lambda source, ocr: NS(tables=[table])
    )
    monkeypatch.setattr("epd_extractor.pipeline.export_pages_markdown", lambda document: {1: "GWP"})
    output = extract_epd(source, profile="en15804-a1", ocr="off")
    assert output.pdf_sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert output.layout_fingerprint == layout_fingerprint(output.layouts)
    assert all(
        v.slot_id and v.source_cell_ids and v.product_context_id
        for r in output.results
        for v in r.values
    )


def test_complementary_result_pages_share_verified_product_identity():
    from epd_extractor.models import IndicatorResult, ModuleValue

    registry = IndicatorRegistry("en15804-a2-ef30")
    rows = [
        IndicatorResult(
            indicator=registry.match(code),
            raw_label=code,
            page_no=page,
            product="PC Strand",
            orientation="row",
            source="table",
            confidence=0.9,
            values=[ModuleValue(module="A1-A3", value=1, status="value")],
        )
        for page, code in [(18, "GWP-total"), (21, "PERE")]
    ]
    contexts = attach_context_ids(rows, [])
    assert rows[0].product_context_id == rows[1].product_context_id
    assert contexts[0].page_numbers == [18, 21]
    contexts = attach_context_ids(rows, [], link_pages=False)
    assert rows[0].product_context_id != rows[1].product_context_id
    assert all(len(context.page_numbers) == 1 for context in contexts)
    # A repeated result key is not evidence of a continuation.
    rows[1].indicator = registry.match("GWP-total")
    contexts = attach_context_ids(rows, [])
    assert rows[0].product_context_id != rows[1].product_context_id


def test_continuation_inherits_identity_only_with_complementary_structure():
    from epd_extractor.models import IndicatorResult, ModuleValue
    from epd_extractor.pipeline import _attach_page_products

    registry = IndicatorRegistry("en15804-a2-ef30")

    def row(page, code):
        return IndicatorResult(
            indicator=registry.match(code),
            raw_label=code,
            page_no=page,
            orientation="row",
            source="table",
            confidence=0.9,
            values=[ModuleValue(module=m, value=1, status="value") for m in ("A1-A3", "C1")],
        )

    rows = [row(1, "GWP-total"), row(2, "PERE")]
    pages = {1: "## Environmental performance - ALPHA42", 2: "| PERE | MJ | A1-A3 | C1 |"}
    _attach_page_products(rows, pages)
    assert rows[1].product == "ALPHA42"
    rows = [row(1, "GWP-total"), row(2, "GWP-total")]
    _attach_page_products(rows, pages)
    assert rows[1].product is None
