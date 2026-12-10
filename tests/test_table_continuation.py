from types import SimpleNamespace as NS

import pytest
from test_table_extractor import _table

from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.layout import build_table_layout
from epd_extractor.models import DocumentExtraction
from epd_extractor.pipeline import _extract_document_results, _resolve_document_tables
from epd_extractor.product_context import attach_context_ids
from epd_extractor.table_continuation import resolve_table_continuations
from epd_extractor.table_extractor import extract_indicators_from_document


def _physical(rows, page, top, headers=(0,), shift=0):
    table = _table(rows, header_rows=headers, page_no=page)
    for cell in table.data.table_cells:
        cell.bbox = NS(
            l=40 + cell.start_col_offset_idx * 90 + shift,
            r=100 + cell.start_col_offset_idx * 90 + shift,
            t=top + cell.start_row_offset_idx * 25,
            b=top + cell.end_row_offset_idx * 25,
            coord_origin="TOPLEFT",
        )
    return table


def _fixtures():
    first = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]],
        1,
        750,
    )
    second = _physical([["SM", "kg", "4", "5", "6"]], 2, 30, headers=())
    return first, second


def _resolve(tables, **kwargs):
    layouts = [build_table_layout(table, i) for i, table in enumerate(tables)]
    registry = IndicatorRegistry("en15804-a2-ef30")
    plan = resolve_table_continuations(
        layouts, registry, page_heights={1: 842, 2: 842, 3: 842}, **kwargs
    )
    results = extract_indicators_from_document(NS(tables=tables), registry, plan.schemas)
    return plan, results, layouts


def test_headerless_fragment_recovers_values_with_separate_header_provenance():
    first, second = _fixtures()
    plan, results, layouts = _resolve([first, second], page_products={1: "Product Alpha"})
    recovered = next(r for r in results if r.page_no == 2)
    assert [(v.module, v.value) for v in recovered.values] == [("A1", 4), ("A2", 5), ("A3", 6)]
    assert recovered.product == "Product Alpha"
    assert recovered.values[0].source_cell_ids == ["page2:table1:cell2"]
    assert recovered.values[0].inherited_header_cell_ids == ["page1:table0:cell2"]
    assert plan.links[0].relationship == "continues_table"
    assert plan.links[0].column_mapping == {0: 0, 1: 1, 2: 2}
    assert not any(c.column_header for c in layouts[1].cells)
    assert not any(c.column_header for c in second.data.table_cells)


@pytest.mark.parametrize("reason", ["different_product", "geometry", "boundary", "scenario"])
def test_does_not_join_fragments_with_conflicting_or_insufficient_evidence(reason):
    first, second = _fixtures()
    products = {1: "Product Alpha"}
    blocked = set()
    if reason == "different_product":
        products[2] = "Product Beta"
    elif reason == "geometry":
        for cell in second.data.table_cells:
            cell.bbox.l += 40
            cell.bbox.r += 40
    elif reason == "boundary":
        for cell in first.data.table_cells:
            cell.bbox.t -= 600
            cell.bbox.b -= 600
    else:
        blocked.add(2)
    plan, results, _ = _resolve([first, second], page_products=products, blocked_pages=blocked)
    assert not plan.links
    assert not any(r.page_no == 2 for r in results)
    assert plan.diagnostics


def test_own_headers_are_authoritative_and_conflicts_do_not_inherit_product():
    first, _ = _fixtures()
    second = _physical([["Indicator", "Unit", "C1", "C2", "D"], ["SM", "kg", "4", "5", "6"]], 2, 30)
    plan, results, _ = _resolve([first, second], page_products={1: "Product Alpha"})
    assert not plan.links
    recovered = next(r for r in results if r.page_no == 2)
    assert [v.module for v in recovered.values] == ["C1", "C2", "D"]
    assert recovered.product is None
    assert not any(v.inherited_header_cell_ids for v in recovered.values)


def test_repeated_indicator_rows_do_not_establish_an_ambiguous_continuation():
    first, second = _fixtures()
    second.data.table_cells[0].text = "PERE"
    second.data.table_cells[1].text = "MJ"
    plan, results, _ = _resolve([first, second], page_products={1: "Product Alpha"})
    assert not plan.links
    assert not any(r.page_no == 2 for r in results)


def test_separate_product_link_across_legend_does_not_inherit_headers():
    first, second = _fixtures()
    legend = _physical([["SM", "Use of secondary materials"]], 2, 300, headers=())
    third = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["HWD", "kg", "7", "8", "9"]],
        3,
        30,
    )
    plan, results, layouts = _resolve(
        [first, second, legend, third], page_products={1: "Product Alpha"}
    )
    assert [link.relationship for link in plan.links] == ["continues_table", "same_product_section"]
    recovered = next(r for r in results if r.page_no == 3)
    assert recovered.product == "Product Alpha"
    assert not any(v.inherited_header_cell_ids for v in recovered.values)
    contexts = attach_context_ids(results, layouts)
    assert len([c for c in contexts if c.kind == "product"]) == 1
    assert next(c for c in contexts if c.kind == "product").page_numbers == [1, 2, 3]


def test_product_columns_inherit_by_position_and_keep_distinct_contexts():
    first, second = _fixtures()
    # Two explicit products sharing a module; a spanning module header is not
    # enough to infer these labels in its absence.
    first = _physical(
        [
            ["", "", "Product Alpha", "Product Beta"],
            ["Indicator", "Unit", "A1-A3", "A1-A3"],
            ["PERE", "MJ", "1", "2"],
        ],
        1,
        730,
        headers=(0, 1),
    )
    second = _physical([["SM", "kg", "4", "5"]], 2, 30, headers=())
    plan, results, layouts = _resolve([first, second])
    recovered = next(r for r in results if r.page_no == 2)
    assert [v.product for v in recovered.values] == ["Product Alpha", "Product Beta"]
    attach_context_ids(results, layouts)
    for prior, current in zip(results[0].values, recovered.values):
        assert prior.product_context_id == current.product_context_id
    assert plan.links


def test_malformed_row_is_not_emitted_as_shifted_partial_values():
    first, _ = _fixtures()
    second = _physical(
        [["SM", "kg", "4", "5", "6"], ["RSF", "MJ", "7", "8", ""], ["NRSF", "MJ", "9", "10", "11"]],
        2,
        30,
        headers=(),
    )
    plan, results, _ = _resolve([first, second])
    assert plan.links
    assert {r.indicator.code for r in results if r.page_no == 2} == {"SM", "NRSF"}


def test_explicit_table_keeps_existing_parser_support_for_unit_abbreviations():
    table = _physical(
        [
            ["Indicator", "Unit", "A1", "A2", "A3"],
            ["PERE", "MJ", "1", "2", "3"],
            ["PM [2]", "disease inc.", "0.001", "0.002", "0.003"],
        ],
        1,
        100,
    )
    plan, results, _ = _resolve([table])
    assert plan.schemas
    assert next(r for r in results if r.indicator.code == "PM").values[1].value == 0.002


def test_pipeline_attaches_links_and_roundtrips_without_changing_layouts():
    first, second = _fixtures()
    doc = NS(tables=[first, second], pages={1: NS(size=NS(height=842)), 2: NS(size=NS(height=842))})
    pages = {1: "# Product Alpha\n| table |", 2: "| SM | kg | 4 | 5 | 6 |"}
    registry = IndicatorRegistry("en15804-a2-ef30")
    layouts = [build_table_layout(t, i) for i, t in enumerate(doc.tables)]
    plan = _resolve_document_tables(doc, pages, registry, layouts)
    results = _extract_document_results(doc, pages, registry, False, plan)
    assert results[-1].values[0].table_link_ids == [plan.links[0].link_id]
    extraction = DocumentExtraction(
        source_pdf="example.pdf",
        requested_profile="auto",
        detected_profile="en15804-a2",
        catalog_profile=registry.profile,
        results=results,
        layouts=layouts,
        table_schemas=list(plan.schemas.values()),
        table_links=plan.links,
    )
    assert DocumentExtraction.model_validate_json(extraction.model_dump_json()) == extraction


def test_plant_or_scenario_heading_blocks_pipeline_inheritance():
    first, second = _fixtures()
    layouts = [build_table_layout(t, i) for i, t in enumerate([first, second])]
    doc = NS(pages={1: NS(size=NS(height=842)), 2: NS(size=NS(height=842))})
    for heading in ["# Recycling scenario", "# TRINO (VC)", "# Product Beta"]:
        plan = _resolve_document_tables(
            doc, {1: "# Product Alpha", 2: heading}, IndicatorRegistry("en15804-a2-ef30"), layouts
        )
        assert not plan.links


def test_rejected_geometry_cannot_fall_back_to_legacy_page_product_inheritance():
    first, _ = _fixtures()
    second = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["SM", "kg", "4", "5", "6"]],
        2,
        30,
        shift=40,
    )
    layouts = [build_table_layout(t, i) for i, t in enumerate([first, second])]
    pages = {1: "# Product Alpha\n| table |", 2: "| SM | kg | 4 | 5 | 6 |"}
    doc = NS(tables=[first, second], pages={})
    registry = IndicatorRegistry("en15804-a2-ef30")
    plan = _resolve_document_tables(doc, pages, registry, layouts)
    results = _extract_document_results(doc, pages, registry, False, plan)
    assert not plan.links
    assert next(r for r in results if r.page_no == 2).product is None


def test_inherited_evidence_survives_benchmark_and_report():
    from epd_benchmark.comparison import compare_extraction
    from epd_benchmark.models import ExpectedValue, SourceRecord, ToleranceConfig
    from epd_benchmark.reporting import _record_html

    first, second = _fixtures()
    plan, results, layouts = _resolve([first, second], page_products={1: "Product Alpha"})
    extraction = DocumentExtraction(
        source_pdf="example.pdf",
        requested_profile="auto",
        detected_profile="en15804-a2",
        catalog_profile="en15804-a2-ef30",
        results=results,
        layouts=layouts,
        table_links=plan.links,
        product_contexts=attach_context_ids(results, layouts),
    )
    record = SourceRecord(
        source="test",
        record_id="test",
        name="Product Alpha",
        dataset_url="https://example.com/data",
        profile="en15804-a2-ef30",
        attribution="Synthetic regression fixture",
    )
    comparison = compare_extraction(
        record,
        [
            ExpectedValue(
                indicator_code="SM",
                indicator_uuid=results[-1].indicator.uuid,
                raw_indicator="SM",
                module="A1",
                value=4,
                raw_value="4",
                status="value",
                unit="kg",
            )
        ],
        extraction,
        ToleranceConfig(),
    )
    diff = next(d for d in comparison.diffs if d.indicator_code == "SM" and d.module == "A1")
    assert diff.status == "match_exact"
    assert diff.inherited_header_cell_ids == ["page1:table0:cell2"]
    assert "Table continuation evidence" in _record_html(comparison)
