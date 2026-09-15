"""Explicit identity-only oracle diagnostics on frozen extraction artifacts."""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from epd_extractor.layout import layout_fingerprint
from epd_extractor.models import DocumentExtraction, ProductContext
from epd_extractor.product_context import context_id

from .comparison import compare_extraction
from .models import EvaluationRun, ExpectedValue


class HeaderOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Reusing a product_id explicitly links positions across tables/pages.
    product_id: str = Field(min_length=1)
    product_label: str = Field(min_length=1)
    slot_id: str | None = None
    page_no: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def one_target(self):
        if (self.slot_id is None) == (self.page_no is None):
            raise ValueError("Specify exactly one of slot_id or page_no.")
        if not self.product_label.strip() or not self.product_id.strip():
            raise ValueError("Product identity must not be blank.")
        return self


class DocumentOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pdf_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    layout_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    headers: list[HeaderOverride] = Field(min_length=1)


class OracleMap(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["oracle_header_map"]
    documents: list[DocumentOverride] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_documents(self):
        if len({x.pdf_sha256 for x in self.documents}) != len(self.documents):
            raise ValueError("Duplicate PDF in oracle map.")
        return self


def apply_header_map(
    extraction: DocumentExtraction, mapping: DocumentOverride
) -> DocumentExtraction:
    """Return a deep copy with identity changes only; never rewrite environmental values."""
    if extraction.evaluation_mode != "automated":
        raise ValueError("Oracle input must be an automated extraction.")
    if extraction.pdf_sha256 != mapping.pdf_sha256:
        raise ValueError("Oracle PDF hash does not match extraction.")
    if not extraction.layouts or not extraction.layout_fingerprint:
        raise ValueError("No cached layout provenance; re-extract this PDF before oracle replay.")
    if (
        extraction.layout_fingerprint != mapping.layout_fingerprint
        or layout_fingerprint(extraction.layouts) != mapping.layout_fingerprint
    ):
        raise ValueError("Oracle layout fingerprint does not match cached geometry.")
    slots = {s.slot_id: s for layout in extraction.layouts for s in layout.slots}
    pages = {layout.page_no for layout in extraction.layouts}
    labels: dict[str, str] = {}
    assigned: set[tuple[int, int]] = set()
    output = extraction.model_copy(deep=True)
    contexts: dict[str, ProductContext] = {}
    for override in mapping.headers:
        if override.product_id in labels and labels[override.product_id] != override.product_label:
            raise ValueError("Conflicting labels for one oracle product_id.")
        labels[override.product_id] = override.product_label
        if override.slot_id is not None and override.slot_id not in slots:
            raise ValueError(f"Unknown oracle slot: {override.slot_id}")
        if override.page_no is not None and override.page_no not in pages:
            raise ValueError(f"Unknown oracle page: {override.page_no}")
        matched = False
        for ri, result in enumerate(output.results):
            for vi, value in enumerate(result.values):
                if not (
                    (override.slot_id is not None and value.slot_id == override.slot_id)
                    or (override.page_no is not None and result.page_no == override.page_no)
                ):
                    continue
                if (ri, vi) in assigned:
                    raise ValueError("Overlapping oracle targets assign the same value twice.")
                assigned.add((ri, vi))
                matched = True
                identity = context_id(
                    f"oracle:{mapping.pdf_sha256}:{override.product_id}", override.product_label
                )
                value.product_context_id = identity
                value.product = override.product_label
                slot = slots.get(override.slot_id)
                context = contexts.setdefault(
                    identity,
                    ProductContext(
                        context_id=identity,
                        label=override.product_label,
                        kind="product",
                        scope=slot.axis if slot else "page",
                        page_no=result.page_no,
                        method="oracle",
                    ),
                )
                if slot:
                    context.slot_ids = sorted(set(context.slot_ids + [slot.slot_id]))
                    context.source_cell_ids = sorted(
                        set(context.source_cell_ids + slot.header_cell_ids)
                    )
        if not matched:
            raise ValueError(
                "Oracle target has no extracted values; identity mapping cannot repair missing numbers."
            )
    output.product_contexts.extend(contexts.values())
    output.evaluation_mode = "oracle_header_map"
    output.warnings.append(
        "ORACLE DIAGNOSTIC: manually supplied product identity; not automated performance."
    )
    return output


def replay_oracle(source_dir: Path, map_path: Path, output_dir: Path) -> EvaluationRun:
    """Replay only the mapped PDFs into a new directory, without conversion or model calls."""
    source_dir = source_dir.expanduser().resolve()
    output_dir = output_dir.expanduser().resolve()
    if output_dir.exists():
        raise ValueError("Oracle output directory must be new; frozen runs cannot be overwritten.")
    source_bytes = (source_dir / "run.json").read_bytes()
    source = EvaluationRun.model_validate_json(source_bytes)
    if source.evaluation_mode != "automated":
        raise ValueError("Oracle replay requires an automated source run.")
    map_bytes = map_path.read_bytes()
    mapping = OracleMap.model_validate_json(map_bytes)
    mappings = {m.pdf_sha256: m for m in mapping.documents}
    observed = set()
    artifacts = []
    for record in source.records:
        if record.pdf_sha256 not in mappings:
            continue
        observed.add(record.pdf_sha256)
        directory = source_dir / "records" / record.record.record_id
        extraction = DocumentExtraction.model_validate_json(
            (directory / "extraction.json").read_bytes()
        )
        expected_bytes = (directory / "expected.json").read_bytes()
        expected = [ExpectedValue.model_validate(x) for x in json.loads(expected_bytes)]
        modified = apply_header_map(extraction, mappings[record.pdf_sha256])
        evaluation = compare_extraction(
            record.record,
            expected,
            modified,
            source.tolerance,
            pdf_path=record.pdf_path,
            pdf_sha256=record.pdf_sha256,
            extraction_path=f"records/{record.record.record_id}/extraction.json",
            warnings=record.warnings,
        )
        evaluation.extraction = None
        artifacts.append((evaluation, modified, expected_bytes))
    if observed != set(mappings):
        raise ValueError("Some mapped PDFs do not occur in the source run.")
    run = source.model_copy(
        update={
            "run_id": output_dir.name,
            "created_at": datetime.now(timezone.utc),
            "evaluation_mode": "oracle_header_map",
            "oracle_map_sha256": hashlib.sha256(map_bytes).hexdigest(),
            "source_run_sha256": hashlib.sha256(source_bytes).hexdigest(),
            "product_adjudicator": "none",
            "product_adjudicator_model": None,
            "records": [item[0] for item in artifacts],
        }
    )
    # Validate every override before creating any output.
    output_dir.mkdir(parents=True, exist_ok=False)
    (output_dir / "oracle-map.json").write_bytes(map_bytes)
    for evaluation, extraction, expected_bytes in artifacts:
        directory = output_dir / "records" / evaluation.record.record_id
        directory.mkdir(parents=True)
        (directory / "extraction.json").write_text(
            extraction.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
        (directory / "expected.json").write_bytes(expected_bytes)
        (directory / "comparison.json").write_text(
            evaluation.model_dump_json(indent=2) + "\n", encoding="utf-8"
        )
    (output_dir / "run.json").write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return run
