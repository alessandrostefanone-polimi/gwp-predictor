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


class ExtractionOptions(BaseModel):
    """Runtime options for one PDF extraction."""

    profile: ProfileName = "auto"
    ocr: Literal["auto", "on", "off"] = "auto"
    include_fallback: bool = True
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


class ModuleValue(BaseModel):
    """One indicator value associated with a lifecycle module."""

    module: str
    scenario: str | None = None
    group: str | None = None
    product: str | None = None
    value: float | None = None
    status: ValueStatus = "value"
    raw_value: str | None = None


class IndicatorResult(BaseModel):
    """Values extracted for one indicator occurrence."""

    indicator: IndicatorDefinition
    raw_label: str
    raw_unit: str | None = None
    product: str | None = None
    values: list[ModuleValue] = Field(default_factory=list)
    page_no: int
    table_index: int | None = None
    orientation: Literal["row", "column", "page_text", "split_table_ocr"]
    source: Literal["table", "page_text"]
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
    results: list[IndicatorResult] = Field(default_factory=list)
    published_indicator_codes: list[str] | None = None
    unmatched_indicators: list[UnmatchedIndicator] = Field(default_factory=list)
    diagnostics: ExtractionDiagnostics = Field(default_factory=ExtractionDiagnostics)
    warnings: list[str] = Field(default_factory=list)
