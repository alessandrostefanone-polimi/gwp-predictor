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


class UnmatchedIndicator(BaseModel):
    """A likely indicator label that could not be mapped safely."""

    raw_label: str
    page_no: int
    table_index: int | None = None


class DocumentExtraction(BaseModel):
    """Complete JSON-serializable extraction result for one PDF."""

    source_pdf: str
    requested_profile: str
    detected_profile: str | None
    catalog_profile: str
    results: list[IndicatorResult] = Field(default_factory=list)
    unmatched_indicators: list[UnmatchedIndicator] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
