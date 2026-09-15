"""Document-local quality checks used to route extraction fallbacks."""

from dataclasses import dataclass

from .indicators import IndicatorRegistry
from .models import ExtractionDiagnostics, ExtractionIssue, IndicatorResult, UnmatchedIndicator


@dataclass(frozen=True)
class QualityAssessment:
    """Internal quality snapshot for one set of document-derived results."""

    result_count: int
    unique_indicator_count: int
    impact_indicator_count: int
    expected_impact_indicator_count: int
    missing_impact_indicators: tuple[str, ...]
    missing_catalog_indicators: tuple[str, ...]
    issues: tuple[ExtractionIssue, ...]

    @property
    def fallback_reasons(self) -> tuple[str, ...]:
        """Return issue codes that warrant a document-local extraction fallback."""

        routed_codes = {"no_results", "incomplete_impact_profile", "unmatched_indicators"}
        return tuple(issue.code for issue in self.issues if issue.code in routed_codes)


def assess_extraction_quality(
    results: list[IndicatorResult],
    registry: IndicatorRegistry,
    unmatched: list[UnmatchedIndicator],
) -> QualityAssessment:
    """Assess completeness without consulting expected values or external databases."""

    extracted_codes = {result.indicator.code for result in results}
    impact_codes = {definition.code for definition in registry.impact_definitions}
    covered_impact_codes = extracted_codes & impact_codes
    missing_impact_codes = tuple(sorted(impact_codes - covered_impact_codes))
    catalog_codes = {definition.code for definition in registry.definitions}
    missing_catalog_codes = tuple(sorted(catalog_codes - extracted_codes))
    issues: list[ExtractionIssue] = []

    if not results:
        issues.append(
            ExtractionIssue(
                code="no_results",
                severity="error",
                message="No recognized ILCD+EPD indicator results were extracted.",
            )
        )
    elif missing_impact_codes:
        issues.append(
            ExtractionIssue(
                code="incomplete_impact_profile",
                severity="warning",
                message=(
                    f"Extracted {len(covered_impact_codes)} of {len(impact_codes)} "
                    f"impact indicators in catalog {registry.profile}."
                ),
                indicator_codes=list(missing_impact_codes),
            )
        )

    if unmatched:
        issues.append(
            ExtractionIssue(
                code="unmatched_indicators",
                severity="warning",
                message=f"Found {len(unmatched)} likely indicator labels that need resolution.",
                indicator_codes=sorted(
                    {
                        candidate.code
                        for item in unmatched
                        for candidate in item.candidates
                    }
                ),
            )
        )

    low_confidence = [result for result in results if result.confidence < 0.6]
    if low_confidence:
        issues.append(
            ExtractionIssue(
                code="low_confidence_results",
                severity="warning",
                message=f"{len(low_confidence)} results have confidence below 0.60.",
                indicator_codes=sorted({result.indicator.code for result in low_confidence}),
            )
        )

    repaired = [result for result in results if result.alignment_repaired]
    if repaired:
        issues.append(
            ExtractionIssue(
                code="repaired_table_alignment",
                severity="info",
                message=(
                    f"Reconstructed {len(repaired)} malformed table rows from ordered "
                    "module/value sequences."
                ),
                indicator_codes=sorted({result.indicator.code for result in repaired}),
            )
        )

    return QualityAssessment(
        result_count=len(results),
        unique_indicator_count=len(extracted_codes),
        impact_indicator_count=len(covered_impact_codes),
        expected_impact_indicator_count=len(impact_codes),
        missing_impact_indicators=missing_impact_codes,
        missing_catalog_indicators=missing_catalog_codes,
        issues=tuple(issues),
    )


def build_diagnostics(
    initial: QualityAssessment,
    final: QualityAssessment,
    *,
    fallback_names: list[str] | None = None,
    fallback_added_results: int = 0,
) -> ExtractionDiagnostics:
    """Build stable public diagnostics from initial and final quality snapshots."""

    names = list(fallback_names or [])
    return ExtractionDiagnostics(
        initial_result_count=initial.result_count,
        final_result_count=final.result_count,
        unique_indicator_count=final.unique_indicator_count,
        impact_indicator_count=final.impact_indicator_count,
        expected_impact_indicator_count=final.expected_impact_indicator_count,
        missing_impact_indicators=list(final.missing_impact_indicators),
        missing_catalog_indicators=list(final.missing_catalog_indicators),
        fallback_attempted=bool(names),
        fallback_names=names,
        fallback_reasons=list(initial.fallback_reasons),
        fallback_added_results=fallback_added_results,
        issues=list(final.issues),
    )
