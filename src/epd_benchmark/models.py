"""Data contracts for benchmark acquisition, comparison, and reporting."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, ConfigDict, Field, model_validator

from epd_extractor.models import (
    ContextKind,
    DocumentExtraction,
    OcrVerification,
    ValueStatus,
)

ComparisonStatus = Literal[
    "match_exact",
    "match_within_tolerance",
    "match_status",
    "numeric_mismatch",
    "missing_extraction",
    "not_published",
    "publication_unknown",
    "uncertain_ocr",
    "rounding_ambiguous",
    "unexpected_extraction",
    "status_mismatch",
    "unit_mismatch",
    "represented_by_aggregate",
]


class SourceRecord(BaseModel):
    """One digital EPD record and its official source locations."""

    source: str
    record_id: str
    name: str
    version: str | None = None
    registration_number: str | None = None
    owner: str | None = None
    reference_product: str | None = None
    product_names: list[str] = Field(default_factory=list)
    manufacturer: str | None = None
    geography: str | None = None
    declared_unit: str | None = None
    profile: str
    dataset_url: str
    pdf_url: str | None = None
    pdf_version: str | None = None
    revision_match: bool | None = None
    source_terms_url: str | None = None
    attribution: str

    @model_validator(mode="after")
    def infer_linked_pdf_revision(self) -> "SourceRecord":
        """Backfill revision metadata when loading legacy manifests and runs."""

        if self.pdf_version is None and self.pdf_url:
            linked = parse_qs(urlparse(self.pdf_url).query).get("version", [None])[0]
            if linked:
                self.pdf_version = linked
        if self.revision_match is None and self.version and self.pdf_version:
            self.revision_match = self.version == self.pdf_version
        return self


class ExpectedValue(BaseModel):
    """One canonical database value used as benchmark ground truth."""

    indicator_code: str
    indicator_uuid: str
    raw_indicator: str
    module: str
    scenario: str | None = None
    unit: str | None = None
    value: Decimal | None = None
    status: ValueStatus = "value"
    raw_value: str


class ManifestEntry(BaseModel):
    """Locally acquired artifacts for one source record."""

    record: SourceRecord
    dataset_path: str
    pdf_path: str | None = None
    pdf_sha256: str | None = None
    fetch_status: Literal["ready", "missing_pdf", "download_failed"]
    error: str | None = None


class BenchmarkManifest(BaseModel):
    """Immutable description of an acquired benchmark sample."""

    schema_version: str = "1"
    created_at: datetime
    source: str
    source_endpoint: str
    requested_limit: int
    start_index: int
    entries: list[ManifestEntry] = Field(default_factory=list)


class ToleranceConfig(BaseModel):
    """Numeric acceptance thresholds used by every cell comparison."""

    absolute: Decimal = Decimal("0.000001")
    relative: Decimal = Decimal("0.001")
    use_pdf_rounding: bool = True


class ExtractionFeatures(BaseModel):
    """Explicit effective switches for controlled extraction comparisons."""
    model_config = ConfigDict(extra="forbid", strict=True)
    include_fallback: bool = True
    table_continuation: bool = True
    native_boundary_recovery: bool = True

    @model_validator(mode="after")
    def validate_dependencies(self):
        if self.native_boundary_recovery and not (self.table_continuation and self.include_fallback):
            raise ValueError("Native recovery requires table_continuation and include_fallback.")
        return self


class ExtractedCell(BaseModel):
    """A flattened value from an extractor result with provenance."""

    indicator_code: str
    module: str
    scenario: str | None = None
    group: str | None = None
    product: str | None = None
    product_context_id: str | None = None
    context_kind: ContextKind = "unknown"
    slot_id: str | None = None
    source_cell_ids: list[str] = Field(default_factory=list)
    inherited_header_cell_ids: list[str] = Field(default_factory=list)
    table_link_ids: list[str] = Field(default_factory=list)
    unit: str | None = None
    value: Decimal | None = None
    status: ValueStatus
    raw_value: str | None = None
    page_no: int
    table_index: int | None = None
    orientation: str
    confidence: float
    derived_from: list[str] = Field(default_factory=list)
    ocr_verification: OcrVerification | None = None


class CellDiff(BaseModel):
    """Explainable comparison for one expected or unexpected cell."""

    indicator_code: str
    module: str
    scenario: str | None = None
    status: ComparisonStatus
    expected_value: Decimal | None = None
    expected_status: ValueStatus | None = None
    expected_raw: str | None = None
    extracted_value: Decimal | None = None
    extracted_status: ValueStatus | None = None
    extracted_raw: str | None = None
    absolute_error: Decimal | None = None
    relative_error: Decimal | None = None
    applied_tolerance: Decimal | None = None
    candidate_count: int = 0
    alignment_ambiguous: bool = False
    page_no: int | None = None
    table_index: int | None = None
    orientation: str | None = None
    group: str | None = None
    product: str | None = None
    product_context_id: str | None = None
    slot_id: str | None = None
    source_cell_ids: list[str] = Field(default_factory=list)
    inherited_header_cell_ids: list[str] = Field(default_factory=list)
    table_link_ids: list[str] = Field(default_factory=list)
    confidence: float | None = None
    comparison_basis: str | None = None
    inconsistency_kind: str | None = None
    related_indicator_code: str | None = None
    message: str | None = None
    verification_state: Literal["unverified"] | None = None
    ocr_verification: OcrVerification | None = None


class ProductAlignmentCandidate(BaseModel):
    """One value-free PDF product context considered during record alignment."""

    context_id: str
    context_kind: ContextKind = "product"
    identity_supported: bool = False
    product: str
    normalized_product: str
    score: float = Field(ge=0, le=1)
    evidence: list[str] = Field(default_factory=list)
    page_numbers: list[int] = Field(default_factory=list)
    table_indexes: list[int] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)


class AdjudicationAttempt(BaseModel):
    status: Literal[
        "selected",
        "abstained",
        "timeout",
        "invalid_response",
        "request_failed",
        "no_eligible_candidates",
        "disabled",
        "not_needed",
    ]
    selected_context_id: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    elapsed_seconds: float = 0
    cached: bool = False
    error: str | None = None


class ProductAlignment(BaseModel):
    """Auditable product-context selection, including abstentions."""

    method: Literal["none", "single", "deterministic", "adjudicated", "failed"]
    selected_context_id: str | None = None
    selected_product: str | None = None
    score: float | None = None
    margin: float | None = None
    candidates: list[ProductAlignmentCandidate] = Field(default_factory=list)
    reason: str | None = None
    adjudication: AdjudicationAttempt | None = None


class RecordEvaluation(BaseModel):
    """Comparison outcome for one online database record."""

    record: SourceRecord
    status: Literal[
        "evaluated",
        "extraction_failed",
        "normalization_failed",
        "alignment_failed",
    ]
    pdf_path: str | None = None
    pdf_sha256: str | None = None
    extraction_path: str | None = None
    expected_count: int = 0
    diff_count: int = 0
    error_count: int = 0
    ambiguous_count: int = 0
    inconsistency_count: int = 0
    product_alignment: ProductAlignment | None = None
    extraction: DocumentExtraction | None = None
    diffs: list[CellDiff] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    evaluation_mode: Literal["automated", "oracle_header_map"] = "automated"


class EvaluationRun(BaseModel):
    """Reproducibility metadata and record results for one run."""

    schema_version: str = "1"
    evaluation_mode: Literal["automated", "oracle_header_map"] = "automated"
    oracle_map_sha256: str | None = None
    source_run_sha256: str | None = None
    run_id: str
    created_at: datetime
    source_manifest: str
    extractor_version: str
    profile_mode: str
    ocr: str
    product_adjudicator: str = "none"
    product_adjudicator_model: str | None = None
    tolerance: ToleranceConfig
    records: list[RecordEvaluation] = Field(default_factory=list)
    extraction_features: dict[str, bool] = Field(default_factory=dict)
    extraction_backend: str = "pipeline"
