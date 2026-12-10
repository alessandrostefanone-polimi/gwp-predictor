"""Public data contracts for EPD extraction."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

ProfileName = Literal[
    "auto",
    "en15804-a1",
    "en15804-a2-ef30",
    "en15804-a2-ef31",
]
ValueStatus = Literal["value", "MND", "MNR", "INA", "AGG", "missing"]
IssueSeverity = Literal["info", "warning", "error"]
ContextKind = Literal["product", "plant", "lifecycle_stage", "section_title", "unknown"]


class LayoutCell(BaseModel):
    """One original cell; spans are half-open, coordinates retain their source origin."""

    cell_id: str
    page_no: int
    table_id: str
    row_start: int
    row_end: int
    col_start: int
    col_end: int
    text: str
    bbox: dict[str, float] | None = None
    coord_origin: str | None = None
    column_header: bool = False
    row_header: bool = False
    source: Literal["docling", "ocr", "native_pdf_text"] = "docling"
    native_char_indices: list[int] = Field(default_factory=list)
    raw_text: str | None = None


class AxisSlot(BaseModel):
    """Physical position whose ID is independent of recognized header text."""

    slot_id: str
    table_id: str
    axis: Literal["row", "column"]
    index: int
    header_cell_ids: list[str] = Field(default_factory=list)


class TableLayout(BaseModel):
    table_id: str
    page_no: int
    cells: list[LayoutCell] = Field(default_factory=list)
    slots: list[AxisSlot] = Field(default_factory=list)


class SchemaColumn(BaseModel):
    module: str
    group: str | None = None
    product: str | None = None
    x: float
    header_cell_ids: list[str] = Field(default_factory=list)


class TableSchema(BaseModel):
    """Resolved reading-order columns; geometry and headers remain document-derived."""

    table_id: str
    columns: list[SchemaColumn] = Field(default_factory=list)
    product: str | None = None
    product_source_table_id: str | None = None
    header_source_table_id: str | None = None


class TableLink(BaseModel):
    link_id: str
    source_table_id: str
    target_table_id: str
    relationship: Literal["continues_table", "same_product_section"]
    column_mapping: dict[int, int] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)


class ProductContext(BaseModel):
    """Document-derived identity evidence, kept separate from physical positions."""

    context_id: str
    label: str
    kind: ContextKind
    scope: Literal["page", "table", "row", "column"]
    page_no: int
    source_cell_ids: list[str] = Field(default_factory=list)
    slot_ids: list[str] = Field(default_factory=list)
    method: Literal["rule", "oracle"] = "rule"
    page_numbers: list[int] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class ExtractionOptions(BaseModel):
    """Runtime options for one PDF extraction."""

    profile: ProfileName = "auto"
    ocr: Literal["auto", "on", "off"] = "auto"
    include_fallback: bool = True
    table_continuation: bool = True
    native_boundary_recovery: bool = True
    debug_dir: Path | None = None


class IndicatorDefinition(BaseModel):
    """Canonical ILCD+EPD indicator metadata."""

    code: str
    uuid: str
    version: str | None = None
    name: str
    unit: str
    unit_group_uuid: str
    profile: str


class OcrReading(BaseModel):
    text: str
    confidence: float | None = None
    render_scale: float


class OcrVerification(BaseModel):
    original_text: str
    original_confidence: float | None = None
    readings: list[OcrReading] = Field(default_factory=list)
    status: Literal["verified", "corrected", "uncertain"]
    selected_text: str | None = None
    reason: str


class ModuleValue(BaseModel):
    """One indicator value associated with a lifecycle module."""

    module: str
    scenario: str | None = None
    group: str | None = None
    product: str | None = None
    product_context_id: str | None = None
    slot_id: str | None = None
    source_cell_ids: list[str] = Field(default_factory=list)
    inherited_header_cell_ids: list[str] = Field(default_factory=list)
    table_link_ids: list[str] = Field(default_factory=list)
    value: float | None = None
    status: ValueStatus = "value"
    raw_value: str | None = None
    ocr_verification: OcrVerification | None = None


class IndicatorResult(BaseModel):
    """Values extracted for one indicator occurrence."""

    indicator: IndicatorDefinition
    raw_label: str
    raw_unit: str | None = None
    product: str | None = None
    product_context_id: str | None = None
    values: list[ModuleValue] = Field(default_factory=list)
    page_no: int
    table_index: int | None = None
    orientation: Literal["row", "column", "page_text", "split_table_ocr"]
    source: Literal["table", "page_text", "native_pdf_text"]
    confidence: float = Field(ge=0, le=1)
    alignment_repaired: bool = False


class IndicatorSuggestion(BaseModel):
    """One non-authoritative catalog candidate for an unmatched label."""

    code: str
    name: str
    score: float = Field(ge=0, le=1)


class UnmatchedIndicator(BaseModel):
    """A likely indicator label that could not be mapped safely."""

    raw_label: str
    page_no: int
    table_index: int | None = None
    raw_unit: str | None = None
    source: Literal["table", "page_text", "split_table_ocr"] = "table"
    candidates: list[IndicatorSuggestion] = Field(default_factory=list)


class ExtractionIssue(BaseModel):
    """A document-local quality signal emitted by the extraction pipeline."""

    code: str
    severity: IssueSeverity
    message: str
    page_no: int | None = None
    table_index: int | None = None
    indicator_codes: list[str] = Field(default_factory=list)


class ExtractionDiagnostics(BaseModel):
    """Explain why document-local fallbacks ran and what they contributed."""

    initial_result_count: int = 0
    final_result_count: int = 0
    unique_indicator_count: int = 0
    impact_indicator_count: int = 0
    expected_impact_indicator_count: int = 0
    missing_impact_indicators: list[str] = Field(default_factory=list)
    missing_catalog_indicators: list[str] = Field(default_factory=list)
    fallback_attempted: bool = False
    fallback_names: list[str] = Field(default_factory=list)
    fallback_reasons: list[str] = Field(default_factory=list)
    fallback_added_results: int = 0
    issues: list[ExtractionIssue] = Field(default_factory=list)


class DocumentExtraction(BaseModel):
    """Complete JSON-serializable extraction result for one PDF."""

    source_pdf: str
    requested_profile: str
    detected_profile: str | None
    catalog_profile: str
    profile_evidence: list[str] = Field(default_factory=list)
    results: list[IndicatorResult] = Field(default_factory=list)
    published_indicator_codes: list[str] | None = None
    # Absence cannot be inferred from the set of positively recognized labels.
    explicitly_absent_indicator_codes: list[str] = Field(default_factory=list)
    unmatched_indicators: list[UnmatchedIndicator] = Field(default_factory=list)
    diagnostics: ExtractionDiagnostics = Field(default_factory=ExtractionDiagnostics)
    warnings: list[str] = Field(default_factory=list)
    layouts: list[TableLayout] = Field(default_factory=list)
    table_schemas: list[TableSchema] = Field(default_factory=list)
    table_links: list[TableLink] = Field(default_factory=list)
    table_link_diagnostics: list[str] = Field(default_factory=list)
    layout_fingerprint: str | None = None
    pdf_sha256: str | None = None
    product_contexts: list[ProductContext] = Field(default_factory=list)
    evaluation_mode: Literal["automated", "oracle_header_map"] = "automated"
    extraction_features: dict[str, bool] = Field(default_factory=dict)
