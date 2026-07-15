"""End-to-end public extraction pipeline."""

from pathlib import Path

from .docling_adapter import convert_pdf, export_pages_markdown
from .indicators import IndicatorRegistry, detect_profile
from .models import DocumentExtraction, ExtractionOptions, IndicatorResult
from .table_extractor import extract_indicators_from_document
from .text_fallback import extract_indicators_from_page_text


def _deduplicate(results: list[IndicatorResult]) -> list[IndicatorResult]:
    deduplicated: dict[tuple, IndicatorResult] = {}
    for result in results:
        values = tuple(
            (value.module, value.scenario, value.group, value.value, value.status)
            for value in result.values
        )
        key = (result.indicator.code, result.page_no, values)
        previous = deduplicated.get(key)
        if previous is None or result.confidence > previous.confidence:
            deduplicated[key] = result
    return sorted(
        deduplicated.values(),
        key=lambda result: (result.page_no, result.table_index or -1, result.indicator.code),
    )


def _value_signature(result: IndicatorResult) -> tuple:
    """Identify the same indicator occurrence across table and fallback parsing."""

    values = tuple(
        (value.module, value.scenario, value.value, value.status)
        for value in result.values
    )
    return result.indicator.code, result.page_no, values


def _write_debug(
    debug_dir: Path, pages: dict[int, str], extraction: DocumentExtraction
) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    for page_no, markdown in pages.items():
        (debug_dir / f"page-{page_no}.md").write_text(markdown, encoding="utf-8")
    (debug_dir / "extraction.json").write_text(
        extraction.model_dump_json(indent=2), encoding="utf-8"
    )


def extract_epd(
    pdf_path: str | Path,
    options: ExtractionOptions | None = None,
    **option_overrides: object,
) -> DocumentExtraction:
    """Extract all recognized ILCD+EPD indicators from a PDF path."""

    if options is not None and option_overrides:
        raise ValueError("Pass either ExtractionOptions or keyword options, not both.")
    options = options or ExtractionOptions(**option_overrides)
    source = Path(pdf_path).expanduser().resolve()
    document = convert_pdf(source, options.ocr)
    pages = export_pages_markdown(document)
    all_text = "\n".join(pages.values())

    warnings: list[str] = []
    if options.profile == "auto":
        catalog_profile, detection_warnings = detect_profile(all_text)
        warnings.extend(detection_warnings)
        detected_profile = (
            catalog_profile.rsplit("-ef", 1)[0]
            if "-ef" in catalog_profile
            else catalog_profile
        )
    else:
        catalog_profile = options.profile
        detected_profile = options.profile
    registry = IndicatorRegistry(catalog_profile)

    structured = extract_indicators_from_document(document, registry)
    fallback: list[IndicatorResult] = []
    if options.include_fallback:
        structured_signatures = {_value_signature(result) for result in structured}
        fallback_candidates = [
            result
            for page_no, markdown in pages.items()
            for result in extract_indicators_from_page_text(page_no, markdown, registry)
        ]
        fallback = [
            result
            for result in fallback_candidates
            if _value_signature(result) not in structured_signatures
        ]
    results = _deduplicate(structured + fallback)
    if not results:
        warnings.append("No ILCD+EPD indicators were extracted.")

    extraction = DocumentExtraction(
        source_pdf=str(source),
        requested_profile=options.profile,
        detected_profile=detected_profile,
        catalog_profile=catalog_profile,
        results=results,
        warnings=warnings,
    )
    if options.debug_dir:
        _write_debug(options.debug_dir, pages, extraction)
    return extraction
