"""Document-only fallback contracts for deterministic and future model extractors.

This module intentionally has no dependency on ``epd_benchmark``. A fallback receives
only the input PDF, its Docling rendering, local catalog metadata, and candidates already
derived from that same document.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .indicators import IndicatorRegistry
from .models import IndicatorResult, TableLayout, UnmatchedIndicator
from .split_table_ocr import extract_split_table_ocr_detailed


@dataclass(frozen=True)
class DocumentFallbackRequest:
    """Document-derived context available to an extraction fallback."""

    source_pdf: Path
    catalog_profile: str
    page_markdown: dict[int, str]
    current_results: tuple[IndicatorResult, ...] = ()
    unmatched_indicators: tuple[UnmatchedIndicator, ...] = ()
    missing_indicator_codes: tuple[str, ...] = ()
    auto_profile: bool = False


@dataclass
class DocumentFallbackOutput:
    """Candidate results returned for deterministic validation and merging."""

    results: list[IndicatorResult] = field(default_factory=list)
    unmatched_indicators: list[UnmatchedIndicator] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    layouts: list[TableLayout] = field(default_factory=list)
    resolved_profile: str | None = None
    profile_text: str = ""


class DocumentExtractionFallback(Protocol):
    """Interface implemented by document-only extraction fallbacks."""

    name: str

    def extract(
        self, request: DocumentFallbackRequest, registry: IndicatorRegistry
    ) -> DocumentFallbackOutput:
        """Extract candidates using only the request and local catalog."""


class TargetedSplitTableOcrFallback:
    """Adapter exposing the existing targeted OCR parser through the fallback contract."""

    name = "targeted_split_table_ocr"

    def extract(
        self, request: DocumentFallbackRequest, registry: IndicatorRegistry
    ) -> DocumentFallbackOutput:
        """Run targeted OCR against the request's local PDF."""

        if request.auto_profile:
            outcome = extract_split_table_ocr_detailed(
                request.source_pdf,
                registry,
                auto_profile=True,
                profile_text="\n".join(request.page_markdown.values()),
            )
        else:
            outcome = extract_split_table_ocr_detailed(request.source_pdf, registry)
        return DocumentFallbackOutput(
            results=outcome.results,
            unmatched_indicators=outcome.unmatched_indicators,
            warnings=outcome.warnings,
            layouts=outcome.layouts,
            resolved_profile=outcome.resolved_profile,
            profile_text=outcome.profile_text,
        )
