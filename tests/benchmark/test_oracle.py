import json
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from epd_benchmark.cli import main
from epd_benchmark.comparison import compare_extraction
from epd_benchmark.models import EvaluationRun, ToleranceConfig
from epd_benchmark.oracle import DocumentOverride, HeaderOverride, OracleMap, apply_header_map
from epd_benchmark.reporting import summarize
from epd_extractor.layout import layout_fingerprint
from epd_extractor.models import AxisSlot, LayoutCell, TableLayout

from .test_comparison import _expected, _extraction, _record

PDF_HASH = "a" * 64


def _artifacts():
    extraction = _extraction("949.54", 949.54, product="ROBILANTE(CN)")
    other = _extraction("825.48", 825.48, product="Product column 7")
    extraction.results.extend(other.results)
    identity = "page11:ocr0"
    slots = [
        AxisSlot(slot_id=f"{identity}:column{i}", table_id=identity, axis="column", index=i)
        for i in (2, 8)
    ]
    cells = []
    for index, (result, slot) in enumerate(zip(extraction.results, slots)):
        result.page_no = 11
        result.values[0].slot_id = slot.slot_id
        result.values[0].source_cell_ids = [f"{identity}:cell{index}"]
        cells.append(
            LayoutCell(
                cell_id=f"{identity}:cell{index}",
                page_no=11,
                table_id=identity,
                row_start=1,
                row_end=2,
                col_start=slot.index,
                col_end=slot.index + 1,
                text=result.values[0].raw_value,
            )
        )
    extraction.layouts = [TableLayout(table_id=identity, page_no=11, cells=cells, slots=slots)]
    extraction.pdf_sha256 = PDF_HASH
    extraction.layout_fingerprint = layout_fingerprint(extraction.layouts)
    mapping = DocumentOverride(
        pdf_sha256=PDF_HASH,
        layout_fingerprint=extraction.layout_fingerprint,
        headers=[
            HeaderOverride(
                product_id="binder", product_label="NEXT BINDER SL05 HI", slot_id=slots[1].slot_id
            )
        ],
    )
    return extraction, mapping


def test_oracle_changes_only_identity_and_leaves_source_untouched():
    extraction, mapping = _artifacts()
    original = extraction.model_dump_json()
    output = apply_header_map(extraction, mapping)
    assert extraction.model_dump_json() == original
    assert output.evaluation_mode == "oracle_header_map"
    for before, after in zip(extraction.results, output.results):
        for a, b in zip(before.values, after.values):
            assert a.model_dump(exclude={"product", "product_context_id"}) == b.model_dump(
                exclude={"product", "product_context_id"}
            )
    record = _record().model_copy(update={"name": "NEXT BINDER SL05 HI"})
    evaluation = compare_extraction(record, [_expected("825.48")], output, ToleranceConfig())
    assert evaluation.status == "evaluated"
    assert evaluation.evaluation_mode == "oracle_header_map"
    assert evaluation.diffs[0].status == "match_exact"
    assert output.layouts == extraction.layouts


@pytest.mark.parametrize(
    "mutation", ["pdf", "fingerprint", "geometry", "slot", "overlap", "legacy"]
)
def test_oracle_rejects_stale_or_ambiguous_mapping(mutation):
    extraction, mapping = _artifacts()
    if mutation == "pdf":
        mapping.pdf_sha256 = "b" * 64
    elif mutation == "fingerprint":
        mapping.layout_fingerprint = "b" * 64
    elif mutation == "geometry":
        extraction.layouts[0].cells[0].text = "changed"
    elif mutation == "slot":
        mapping.headers[0].slot_id = "missing"
    elif mutation == "overlap":
        mapping.headers.append(
            HeaderOverride(product_id="binder", product_label="NEXT BINDER SL05 HI", page_no=11)
        )
    else:
        extraction.layouts = []
    before = extraction.model_dump_json()
    with pytest.raises(ValueError):
        apply_header_map(extraction, mapping)
    assert extraction.model_dump_json() == before


def test_map_rejects_numeric_overrides_and_two_targets():
    with pytest.raises(ValidationError):
        HeaderOverride(product_id="x", product_label="Product X", slot_id="c1", value=42)
    with pytest.raises(ValidationError):
        HeaderOverride(product_id="x", product_label="Product X", slot_id="c1", page_no=1)


def test_oracle_cli_writes_separate_labeled_artifacts(tmp_path):
    extraction, mapping = _artifacts()
    record = _record().model_copy(update={"name": "NEXT BINDER SL05 HI"})
    evaluation = compare_extraction(
        record, [_expected("825.48")], extraction, ToleranceConfig(), pdf_sha256=PDF_HASH
    )
    evaluation.extraction = None
    run = EvaluationRun(
        run_id="automated",
        created_at=datetime.now(timezone.utc),
        source_manifest="manifest.json",
        extractor_version="test",
        profile_mode="source",
        ocr="auto",
        tolerance=ToleranceConfig(),
        records=[evaluation],
    )
    source = tmp_path / "automated"
    directory = source / "records" / record.record_id
    directory.mkdir(parents=True)
    (directory / "extraction.json").write_text(extraction.model_dump_json())
    (directory / "expected.json").write_text(
        json.dumps([_expected("825.48").model_dump(mode="json")])
    )
    (source / "run.json").write_text(run.model_dump_json())
    original = {str(p): p.read_bytes() for p in source.rglob("*.json")}
    path = tmp_path / "map.json"
    path.write_text(OracleMap(mode="oracle_header_map", documents=[mapping]).model_dump_json())
    output = tmp_path / "oracle"
    assert (
        main(["oracle-replay", str(source), "--header-map", str(path), "--output-dir", str(output)])
        == 0
    )
    replay = EvaluationRun.model_validate_json((output / "run.json").read_text())
    assert replay.evaluation_mode == "oracle_header_map"
    assert replay.oracle_map_sha256 and replay.source_run_sha256
    assert replay.records[0].diffs[0].status == "match_exact"
    assert {str(p): p.read_bytes() for p in source.rglob("*.json")} == original
    assert "ORACLE DIAGNOSTIC" in (output / "reports/report.html").read_text()
    assert "ORACLE DIAGNOSTIC" in (output / f"reports/records/{record.record_id}.html").read_text()
    assert "oracle_header_map" in (output / "reports/diffs.csv").read_text()
    assert "ORACLE DIAGNOSTIC" in (output / "reports/report.md").read_text()
    assert (
        main(["oracle-replay", str(source), "--header-map", str(path), "--output-dir", str(output)])
        == 2
    )
    replay.evaluation_mode = "automated"
    with pytest.raises(ValueError, match="Cannot combine"):
        summarize(replay)


def test_oracle_product_ids_are_opaque_even_with_equal_labels():
    extraction, mapping = _artifacts()
    mapping.headers = [
        HeaderOverride(product_id=product_id, product_label="Product Alpha", slot_id=slot.slot_id)
        for product_id, slot in zip(("alpha+", "alpha-"), extraction.layouts[0].slots)
    ]
    output = apply_header_map(extraction, mapping)
    assert (
        output.results[0].values[0].product_context_id
        != output.results[1].values[0].product_context_id
    )


def test_automated_runner_rejects_oracle_cache(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from epd_benchmark.models import ManifestEntry
    from epd_benchmark.runner import _evaluate_entry

    extraction, mapping = _artifacts()
    record = _record()
    run_dir = tmp_path / "run"
    record_dir = run_dir / "records" / record.record_id
    record_dir.mkdir(parents=True)
    (record_dir / "extraction.json").write_text(
        apply_header_map(extraction, mapping).model_dump_json()
    )
    (tmp_path / "dataset.json").write_text("{}")
    monkeypatch.setattr(
        "epd_benchmark.runner._adapter",
        lambda name: SimpleNamespace(
            normalize_ground_truth=lambda record, dataset: ([_expected("10")], [])
        ),
    )
    entry = ManifestEntry(
        record=record,
        dataset_path="dataset.json",
        pdf_path="fixture.pdf",
        pdf_sha256=PDF_HASH,
        fetch_status="ready",
    )
    result = _evaluate_entry(
        {
            "workspace": str(tmp_path),
            "run_dir": str(run_dir),
            "entry": entry.model_dump(mode="json"),
            "tolerance": ToleranceConfig().model_dump(mode="json"),
            "force": False,
        }
    )
    assert result.status == "extraction_failed"
    assert "Oracle extractions cannot be reused" in result.error
