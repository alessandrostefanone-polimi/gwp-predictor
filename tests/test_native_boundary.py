from pathlib import Path
from types import SimpleNamespace as NS

import pytest
from test_table_continuation import _physical

from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.layout import build_table_layout
from epd_extractor.native_boundary import (
    BoundaryText,
    NativeWord,
    read_boundary_words,
    recover_orphan_rows,
)
from epd_extractor.pipeline import (
    _extract_document_results,
    _native_heading_conflicts,
    _resolve_document_tables,
)
from epd_extractor.product_context import attach_context_ids


def _words(label="FW", unit="m3", values=("1", "2", "3"), y=35):
    return [
        NativeWord(
            text, (70 + i * 90 - len(text) * 2, y, 70 + i * 90 + len(text) * 2, y + 8), (i * 10,)
        )
        for i, text in enumerate((label, unit, *values))
    ]


def _fixture(monkeypatch, words=None, tables=None, pages=None):
    source = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]], 1, 750
    )
    tables = tables or [source]
    doc = NS(tables=tables, pages={1: NS(size=NS(height=842)), 2: NS(size=NS(height=842))})
    pages = pages or {1: "# Product Alpha\n| table |", 2: ""}
    layouts = [build_table_layout(t, i) for i, t in enumerate(tables)]
    original = [layout.model_dump() for layout in layouts]
    registry = IndicatorRegistry("en15804-a2-ef30")
    plan = _resolve_document_tables(doc, pages, registry, layouts)
    monkeypatch.setattr(
        "epd_extractor.native_boundary.read_boundary_words",
        lambda path, page: BoundaryText(842, _words() if words is None else words),
    )
    recovered = recover_orphan_rows(
        Path("source.pdf"),
        layouts,
        plan.schemas,
        registry,
        {1: 842, 2: 842},
        heading_conflicts=_native_heading_conflicts,
    )
    assert [layout.model_dump() for layout in layouts] == original
    layouts.extend(recovered.layouts)
    plan = _resolve_document_tables(doc, pages, registry, layouts)
    plan.native_layouts = recovered.layouts
    results = _extract_document_results(doc, pages, registry, False, plan)
    return recovered, plan, results, layouts


def test_orphan_row_inherits_schema_and_product_with_native_provenance(monkeypatch):
    recovery, plan, results, layouts = _fixture(monkeypatch)
    assert len(recovery.layouts) == 1
    result = next(r for r in results if r.indicator.code == "FW")
    assert result.page_no == 2 and result.product == "Product Alpha"
    assert result.source == "native_pdf_text"
    assert [(v.module, v.value) for v in result.values] == [("A1", 1), ("A2", 2), ("A3", 3)]
    assert result.values[0].inherited_header_cell_ids == ["page1:table0:cell2"]
    assert result.values[0].table_link_ids == [plan.links[0].link_id]
    cell = next(c for c in layouts[-1].cells if c.cell_id == result.values[0].source_cell_ids[0])
    assert cell.source == "native_pdf_text" and cell.native_char_indices == [20]
    contexts = attach_context_ids(results, layouts)
    assert next(c for c in contexts if c.kind == "product").page_numbers == [1, 2]


@pytest.mark.parametrize("case", ["missing", "extra", "text", "shifted", "wrong_unit", "repeated"])
def test_rejects_unverifiable_or_ambiguous_rows(monkeypatch, case):
    words = _words()
    if case == "missing":
        words.pop()
    elif case == "extra":
        words[2] = NativeWord("1 9", words[2].box, words[2].char_indices)
    elif case == "text":
        words[2] = NativeWord("unknown 1", words[2].box, words[2].char_indices)
    elif case == "shifted":
        words = words[:2] + [
            NativeWord(w.text, (w.box[0] + 25, w.box[1], w.box[2] + 25, w.box[3]), w.char_indices)
            for w in words[2:]
        ]
    elif case == "wrong_unit":
        words[1] = NativeWord("MJ", words[1].box, words[1].char_indices)
    else:
        words = _words(label="PERE", unit="MJ")
    recovery, _, results, _ = _fixture(monkeypatch, words)
    assert not recovery.layouts
    assert recovery.diagnostics
    assert not any(r.source == "native_pdf_text" for r in results)


@pytest.mark.parametrize("heading", ["Product Beta", "Recycling scenario", "TRINO (VC)"])
def test_native_heading_above_row_blocks_inheritance(monkeypatch, heading):
    words = [NativeWord(heading, (40, 12, 160, 20), (100,))] + _words()
    recovery, _, results, _ = _fixture(monkeypatch, words)
    assert not recovery.layouts and recovery.diagnostics
    assert not any(r.indicator.code == "FW" for r in results)


def test_docling_product_conflict_cannot_be_bypassed_by_native_recovery(monkeypatch):
    _, plan, results, _ = _fixture(monkeypatch, pages={1: "# Product Alpha", 2: "# Product Beta"})
    assert not plan.links
    assert not any(r.indicator.code == "FW" for r in results)


def test_wrapped_exponent_is_joined_only_in_its_physical_column(monkeypatch):
    words = _words(values=("1.23E-", "2", "3"))
    words.append(NativeWord("02", (246, 45, 254, 53), (100, 101)))
    recovery, _, results, _ = _fixture(monkeypatch, words)
    assert recovery.layouts
    result = next(r for r in results if r.indicator.code == "FW")
    assert result.values[0].raw_value == "1.23E- 02"
    assert result.values[0].value == 0.0123


def test_no_duplicate_when_native_row_is_inside_an_existing_table(monkeypatch):
    source = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]], 1, 750
    )
    current = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["FW", "m3", "4", "5", "6"]], 2, 30
    )
    recovery, _, results, _ = _fixture(monkeypatch, _words(y=60), [source, current])
    assert not recovery.layouts
    assert len([r for r in results if r.indicator.code == "FW"]) == 1


def test_rows_outside_boundary_band_and_scans_are_ignored(monkeypatch):
    for words in [_words(y=250), []]:
        recovery, _, results, _ = _fixture(monkeypatch, words)
        assert not recovery.layouts
        assert not any(r.source == "native_pdf_text" for r in results)


def test_two_orphan_indicators_share_one_verified_fragment(monkeypatch):
    words = _words() + [
        NativeWord(w.text, w.box, tuple(i + 100 for i in w.char_indices))
        for w in _words(label="SM", unit="kg", values=("4", "5", "6"), y=60)
    ]
    recovery, _, results, _ = _fixture(monkeypatch, words)
    assert len(recovery.layouts) == 1
    assert {r.indicator.code for r in results if r.source == "native_pdf_text"} == {"FW", "SM"}


def test_native_reader_uses_character_positions_and_closes_pdf_resources(monkeypatch):
    # Model the actual PDFium API: pages/text pages expose close(), not context managers.
    closed = []
    raw = "FW m3 1 2 3\nOutside"
    text = NS(
        count_chars=lambda: len(raw),
        get_text_range=lambda i, n: raw[i : i + n],
        get_charbox=lambda i: (
            40 + i * 5,
            780 if i < 12 else 400,
            44 + i * 5,
            788 if i < 12 else 408,
        ),
        close=lambda: closed.append("text"),
    )
    page = NS(
        get_height=lambda: 842, get_textpage=lambda: text, close=lambda: closed.append("page")
    )

    class Pdf:
        def __getitem__(self, index):
            assert index == 1
            return page

        def close(self):
            closed.append("pdf")

    monkeypatch.setattr("pypdfium2.PdfDocument", lambda path: Pdf())
    native = read_boundary_words(Path("source.pdf"), 2)
    assert [w.text for w in native.words] == ["FW", "m3", "1", "2", "3"]
    assert native.words[0].char_indices == (0, 1)
    assert closed == ["text", "page", "pdf"]


def test_legacy_layout_fingerprints_do_not_change_without_native_metadata():
    import hashlib
    import json

    from epd_extractor.layout import layout_fingerprint

    layout = build_table_layout(_physical([["FW", "m3", "1", "2"]], 1, 100, headers=()), 0)
    legacy = layout.model_dump(mode="json")
    for cell in legacy["cells"]:
        cell.pop("native_char_indices")
        cell.pop("raw_text")
    assert (
        layout_fingerprint([layout])
        == hashlib.sha256(json.dumps([legacy], sort_keys=True).encode()).hexdigest()
    )


def test_pipeline_runs_native_recovery_without_ocr_or_database_values(monkeypatch, tmp_path):
    from epd_extractor.models import DocumentExtraction
    from epd_extractor.pipeline import extract_epd

    table = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]], 1, 750
    )
    doc = NS(tables=[table], pages={1: NS(size=NS(height=842)), 2: NS(size=NS(height=842))})
    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda path, ocr: doc)
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown", lambda doc: {1: "# Product Alpha", 2: ""}
    )
    monkeypatch.setattr(
        "epd_extractor.native_boundary.read_boundary_words",
        lambda path, page: BoundaryText(842, _words(unit="m³", values=("0", "MND", "3"))),
    )
    path = tmp_path / "source.pdf"
    path.write_bytes(b"synthetic PDF; conversion is mocked")
    extraction = extract_epd(path, profile="en15804-a2-ef30", ocr="off")
    result = next(r for r in extraction.results if r.indicator.code == "FW")
    assert result.values[0].value == 0
    assert result.values[1].status == "MND" and result.values[1].value is None
    cells = [
        c for layout in extraction.layouts for c in layout.cells if c.source == "native_pdf_text"
    ]
    assert cells[1].raw_text == "m³" and cells[1].text == "m3"
    assert extraction.table_links and extraction.product_contexts
    assert DocumentExtraction.model_validate_json(extraction.model_dump_json()) == extraction


def test_recovery_never_reads_pdf_when_no_schema_is_available(monkeypatch):
    def unexpected_read(*args):
        raise AssertionError("No native text should be read without a preceding schema")

    monkeypatch.setattr("epd_extractor.native_boundary.read_boundary_words", unexpected_read)
    recovery = recover_orphan_rows(
        Path("source.pdf"),
        [],
        {},
        IndicatorRegistry("en15804-a2-ef30"),
        {1: 842, 2: 842},
        heading_conflicts=_native_heading_conflicts,
    )
    assert not recovery.layouts and not recovery.diagnostics


def test_existing_page_text_observation_does_not_duplicate_recovered_row(monkeypatch):
    _, plan, results, _ = _fixture(monkeypatch)
    native = next(result for result in results if result.indicator.code == "FW")
    duplicate = native.model_copy(
        update={"product": None, "source": "page_text", "table_index": None}
    )
    monkeypatch.setattr(
        "epd_extractor.pipeline.extract_indicators_from_page_text",
        lambda page, text, registry: [duplicate] if page == 2 else [],
    )
    source = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]], 1, 750
    )
    combined = _extract_document_results(
        NS(tables=[source]),
        {1: "# Product Alpha", 2: ""},
        IndicatorRegistry("en15804-a2-ef30"),
        True,
        plan,
    )
    assert len([result for result in combined if result.indicator.code == "FW"]) == 1


@pytest.mark.parametrize(
    "continuation,native,expect_fw",
    [(False, False, False), (True, False, False), (True, True, True)],
)
def test_ablation_switches_gate_real_recovery_path(
    monkeypatch, tmp_path, continuation, native, expect_fw
):
    from epd_extractor.pipeline import extract_epd

    table = _physical(
        [["Indicator", "Unit", "A1", "A2", "A3"], ["PERE", "MJ", "1", "2", "3"]], 1, 750
    )
    doc = NS(tables=[table], pages={1: NS(size=NS(height=842)), 2: NS(size=NS(height=842))})
    monkeypatch.setattr("epd_extractor.pipeline.convert_pdf", lambda path, ocr: doc)
    monkeypatch.setattr(
        "epd_extractor.pipeline.export_pages_markdown", lambda doc: {1: "# Product Alpha", 2: ""}
    )
    reads = []

    def read(path, page):
        reads.append(page)
        return BoundaryText(842, _words())

    monkeypatch.setattr("epd_extractor.native_boundary.read_boundary_words", read)
    path = tmp_path / "source.pdf"
    path.write_bytes(b"PDF conversion mocked")
    output = extract_epd(
        path,
        profile="en15804-a2-ef30",
        ocr="off",
        table_continuation=continuation,
        native_boundary_recovery=native,
    )
    assert any(r.indicator.code == "FW" for r in output.results) == expect_fw
    assert bool(reads) == expect_fw
    assert bool(output.table_links) == expect_fw
    assert output.extraction_features["native_boundary_recovery"] == expect_fw
