"""End-to-end public extraction pipeline."""

import hashlib
import re
from pathlib import Path

from .docling_adapter import convert_pdf, export_pages_markdown
from .fallbacks import DocumentFallbackRequest, TargetedSplitTableOcrFallback
from .indicators import IndicatorRegistry, detect_profile
from .layout import build_table_layout, layout_fingerprint
from .models import (
    DocumentExtraction,
    ExtractionOptions,
    IndicatorResult,
    UnmatchedIndicator,
)
from .native_boundary import recover_orphan_rows
from .normalization import normalize_text, normalized_key, units_compatible
from .product_context import (
    attach_context_ids,
    classify_context,
    clean_product_label,
    complete_product_label,
)
from .quality import assess_extraction_quality, build_diagnostics
from .table_continuation import TableResolution, resolve_table_continuations
from .table_extractor import (
    extract_indicators_from_document,
    extract_indicators_from_layout,
    find_unmatched_indicators_in_document,
)
from .text_fallback import extract_indicators_from_page_text


def _deduplicate(results: list[IndicatorResult]) -> list[IndicatorResult]:
    deduplicated: dict[tuple, IndicatorResult] = {}
    for result in results:
        values = tuple(
            (
                value.module,
                value.scenario,
                value.group,
                value.product_context_id or value.product,
                value.slot_id if value.product else None,
                value.value,
                value.status,
            )
            for value in result.values
        )
        key = (
            result.indicator.code,
            result.page_no,
            result.table_index,
            result.product_context_id or result.product,
            values,
        )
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
        (value.module, value.scenario, value.product, value.value, value.status)
        for value in result.values
    )
    return result.indicator.code, result.page_no, result.product, values


def _coverage_key(result: IndicatorResult, value: object) -> tuple:
    product = getattr(value, "product", None) or result.product
    return (
        result.indicator.code,
        getattr(value, "module", None),
        getattr(value, "scenario", None),
        getattr(value, "product_context_id", None)
        or result.product_context_id
        or (
            (result.table_index, getattr(value, "slot_id", None), normalized_key(product))
            if product
            else None
        ),
    )


def _merge_novel_results(
    existing: list[IndicatorResult], candidates: list[IndicatorResult]
) -> tuple[list[IndicatorResult], int]:
    """Add fallback cells only when they expand document-derived key coverage."""

    covered = {_coverage_key(result, value) for result in existing for value in result.values}
    additions: list[IndicatorResult] = []
    for candidate in candidates:
        novel_values = [
            value for value in candidate.values if _coverage_key(candidate, value) not in covered
        ]
        if not novel_values:
            continue
        addition = candidate.model_copy(update={"values": novel_values}, deep=True)
        additions.append(addition)
        covered.update(_coverage_key(addition, value) for value in novel_values)
    return _deduplicate(existing + additions), len(additions)


def _deduplicate_unmatched(
    items: list[UnmatchedIndicator], results: list[IndicatorResult]
) -> list[UnmatchedIndicator]:
    matched_labels = {
        (result.raw_label.casefold(), result.page_no, result.table_index) for result in results
    }
    unique: dict[tuple[str, int, int | None, str], UnmatchedIndicator] = {}
    for item in items:
        if (item.raw_label.casefold(), item.page_no, item.table_index) in matched_labels:
            continue
        key = (item.raw_label.casefold(), item.page_no, item.table_index, item.source)
        unique[key] = item
    return sorted(
        unique.values(),
        key=lambda item: (item.page_no, item.table_index or -1, item.raw_label.casefold()),
    )


def _recovery_aliases(
    unmatched: list[UnmatchedIndicator],
    missing_codes: tuple[str, ...],
    registry: IndicatorRegistry,
) -> dict[str, str]:
    """Select unambiguous fuzzy suggestions for a document-local recovery pass."""

    missing = set(missing_codes)
    definitions = {definition.code: definition for definition in registry.definitions}
    aliases: dict[str, str] = {}
    for item in unmatched:
        candidates = [
            candidate
            for candidate in item.candidates
            if candidate.code in missing
            and (
                not item.raw_unit
                or units_compatible(item.raw_unit, definitions[candidate.code].unit)
            )
        ]
        if not candidates:
            continue
        best = candidates[0]
        second_score = candidates[1].score if len(candidates) > 1 else 0.0
        if best.score >= 0.74 and best.score - second_score >= 0.05:
            aliases[item.raw_label] = best.code
    return aliases


def _recover_incomplete_tables(
    document: object,
    pages: dict[int, str],
    registry: IndicatorRegistry,
    unmatched: list[UnmatchedIndicator],
    missing_codes: tuple[str, ...],
    resolution: TableResolution | None = None,
) -> list[IndicatorResult]:
    """Re-read structured tables with safe aliases suggested by the same document."""

    aliases = _recovery_aliases(unmatched, missing_codes, registry)
    if not aliases:
        return []
    recovery_registry = registry.with_aliases(aliases)
    target_codes = set(aliases.values())
    recovered = [
        result
        for result in extract_indicators_from_document(
            document, recovery_registry, resolution.schemas if resolution else None
        )
        if result.indicator.code in target_codes
    ]
    return _attach_page_products(recovered, pages, inherit=resolution is None)


def _published_indicator_codes(
    text: str,
    registry: IndicatorRegistry,
    results: list[IndicatorResult],
    unmatched: list[UnmatchedIndicator],
) -> list[str]:
    """Collect document evidence that an indicator is actually published in the PDF."""

    codes = {result.indicator.code for result in results} | registry.find_mentions(text)
    for item in unmatched:
        if not item.candidates:
            continue
        best = item.candidates[0]
        second_score = item.candidates[1].score if len(item.candidates) > 1 else 0.0
        if best.score >= 0.74 and best.score - second_score >= 0.05:
            codes.add(best.code)
    return sorted(codes)


_GENERIC_CONTEXT = {
    "environmental information",
    "environmental performance",
    "performance ambientali",
    "prestazioni ambientali",
    "environmental impacts",
    "impact assessment",
    "resource use",
    "results",
    "waste categories",
}

_PRODUCT_TERM_RE = re.compile(
    r"\b(product|prodotto|type|tipo|model|modello|variant|variante)\b",
    re.IGNORECASE,
)
_PERFORMANCE_CONTEXT_RE = re.compile(
    r"\b(environmental\s+(?:performance|results?|information)|"
    r"(?:prestazioni|performance)\s+ambientali)\b",
    re.IGNORECASE,
)
_IDENTITY_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9][A-Za-z0-9/.,+_-]{3,}")
_NON_PRODUCT_CODES = {"en15804", "iso14025", "iso21930"}


def _variant_identity_tokens(value: str) -> list[str]:
    """Return code-like tokens containing both letters and digits."""

    tokens: list[str] = []
    for match in _IDENTITY_TOKEN_RE.finditer(value):
        token = match.group(0).strip(".,")
        key = normalized_key(token)
        if (
            len(key) >= 4
            and any(character.isalpha() for character in key)
            and any(character.isdigit() for character in key)
            and key not in _NON_PRODUCT_CODES
        ):
            tokens.append(token)
    return tokens


def _product_candidate(value: str, *, is_heading: bool) -> tuple[int, str] | None:
    """Score one value-free page line as a possible product identity."""

    normalized = normalize_text(value).strip("*_ `")
    lowered = normalized.casefold()
    if (
        not normalized
        or len(normalized) > 180
        or lowered in _GENERIC_CONTEXT
        or classify_context(normalized) in {"plant", "lifecycle_stage", "section_title"}
    ):
        return None

    has_product_term = bool(_PRODUCT_TERM_RE.search(normalized))
    has_performance_context = bool(_PERFORMANCE_CONTEXT_RE.search(normalized))
    variants = _variant_identity_tokens(normalized)
    label = normalized

    # Section labels commonly place the actual identity after a colon or spaced dash.
    # Strip the generic prefix so punctuation differences do not dilute identity scoring.
    parts = re.split(r"\s+(?:-|\||:)\s*|:\s+", normalized, maxsplit=1)
    if len(parts) == 2 and parts[1].strip():
        prefix, suffix = parts[0].strip(), parts[1].strip()
        if _PRODUCT_TERM_RE.search(prefix) or _PERFORMANCE_CONTEXT_RE.search(prefix):
            label = suffix
            variants = _variant_identity_tokens(label)

    if not (has_product_term or has_performance_context or variants):
        return None

    letters = [character for character in normalized if character.isalpha()]
    mostly_uppercase = (
        bool(letters) and sum(character.isupper() for character in letters) / len(letters) >= 0.75
    )
    score = (
        2 * int(is_heading)
        + 3 * int(has_product_term)
        + 3 * int(has_performance_context)
        + min(4, 2 * len(variants))
        + int(mostly_uppercase)
        + int(label != normalized)
    )
    label = clean_product_label(label)
    return (score, label) if complete_product_label(label) else None


def _legacy_page_product_context(markdown: str) -> str | None:
    """Return a narrow fallback for older explicit product/dimension headings."""

    candidates: list[tuple[int, str]] = []
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("|") or line.startswith("<!--"):
            continue
        is_heading = bool(re.match(r"^#{1,6}\s+", line))
        value = re.sub(r"^#{1,6}\s+", "", line).strip("*_ `")
        lowered = value.casefold()
        if (
            not value
            or len(value) > 180
            or lowered in _GENERIC_CONTEXT
            or classify_context(value) in {"plant", "lifecycle_stage", "section_title"}
        ):
            continue
        explicit = bool(
            re.search(
                r"\b(product|prodotto|type|tipo|model|modello|variant|variante)\b",
                lowered,
            )
            or re.search(r"\d+\s*[xÃ—]\s*\d+", lowered)
        )
        if explicit:
            score = 3 + 2 * int(is_heading) + int(bool(re.search(r"\d", value)))
            candidates.append((score, value))
    return max(candidates, default=(0, None), key=lambda item: item[0])[1]


def _page_product_context(markdown: str) -> str | None:
    """Choose an unambiguous product-like heading or line from one rendered page."""

    candidates: dict[str, tuple[int, str]] = {}
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("|") or line.startswith("<!--"):
            continue
        is_heading = bool(re.match(r"^#{1,6}\s+", line))
        value = re.sub(r"^#{1,6}\s+", "", line).strip("*_ `")
        candidate = _product_candidate(value, is_heading=is_heading)
        if candidate is None:
            continue
        score, label = candidate
        key = normalized_key(label)
        previous = candidates.get(key)
        if previous is None or score > previous[0]:
            candidates[key] = (score, label)

    ranked = sorted(candidates.values(), key=lambda item: (-item[0], item[1].casefold()))
    if not ranked:
        return _legacy_page_product_context(markdown)
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 2:
        return None
    return ranked[0][1]


def _attach_page_products(
    results: list[IndicatorResult], pages: dict[int, str], *, inherit: bool = True
) -> list[IndicatorResult]:
    contexts = {page_no: _page_product_context(text) for page_no, text in pages.items()}
    by_page: dict[int, list[IndicatorResult]] = {}
    for result in results:
        by_page.setdefault(result.page_no, []).append(result)
    for page_no in sorted(by_page):
        if not inherit:
            break
        if contexts.get(page_no) or not contexts.get(page_no - 1):
            continue
        current, prior = by_page[page_no], by_page.get(page_no - 1, [])
        # No inheritance across ambiguous/new headings, product columns, or repeated
        # indicators. Matching module/scenario structure supplies continuation evidence.
        text = pages.get(page_no, "")
        competing_heading = any(
            _product_candidate(
                re.sub(r"^#{1,6}\s*", "", line.strip()), is_heading=line.startswith("#")
            )
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith(("|", "<!--"))
        )
        if competing_heading or any(v.product for r in current + prior for v in r.values):
            continue
        current_codes = {r.indicator.code for r in current}
        prior_codes = {r.indicator.code for r in prior}
        current_modules = {(v.module, v.scenario) for r in current for v in r.values}
        prior_modules = {(v.module, v.scenario) for r in prior for v in r.values}
        if (
            prior
            and not current_codes & prior_codes
            and len(current_modules) > 1
            and current_modules == prior_modules
            and "|" in text
        ):
            contexts[page_no] = contexts[page_no - 1]
    for result in results:
        if result.product is None and not any(value.product for value in result.values):
            result.product = contexts.get(result.page_no)
    return results


def _extract_document_results(
    document: object,
    pages: dict[int, str],
    registry: IndicatorRegistry,
    include_fallback: bool,
    resolution: TableResolution | None = None,
) -> list[IndicatorResult]:
    structured = extract_indicators_from_document(
        document, registry, resolution.schemas if resolution else None
    )
    if resolution:
        structured.extend(
            result for layout in resolution.native_layouts
            if layout.table_id in resolution.schemas
            for result in extract_indicators_from_layout(
                layout, int(layout.table_id.rsplit("table", 1)[1]), registry,
                resolution.schemas[layout.table_id],
            )
        )
    fallback: list[IndicatorResult] = []
    if include_fallback:
        structured_signatures = {_value_signature(result) for result in structured}
        # The same orphan row may also survive as an unlabeled page-text block.
        # Suppress exact duplicate observations, retaining native cell geometry;
        # this does not choose a product using benchmark values.
        native_signatures = {
            _value_signature(result.model_copy(update={"product": None}))
            for result in structured if result.source == "native_pdf_text"
        }
        fallback_candidates = [
            result
            for page_no, markdown in pages.items()
            for result in extract_indicators_from_page_text(page_no, markdown, registry)
        ]
        fallback = [
            result
            for result in fallback_candidates
            if _value_signature(result) not in structured_signatures
            and not (result.product is None and _value_signature(result) in native_signatures)
        ]
    results = _deduplicate(_attach_page_products(
        structured + fallback, pages, inherit=resolution is None
    ))
    _attach_table_links(results, resolution)
    return results


def _attach_table_links(results: list[IndicatorResult], resolution: TableResolution | None) -> None:
    if resolution is None:
        return
    for result in results:
        identity = f"page{result.page_no}:table{result.table_index}"
        schema = resolution.schemas.get(identity)
        if schema and schema.product and not result.product and not any(v.product for v in result.values):
            result.product = schema.product
        links = [link.link_id for link in resolution.links if link.target_table_id == identity]
        for value in result.values:
            value.table_link_ids = list(dict.fromkeys(value.table_link_ids + links))


def _resolve_document_tables(document, pages, registry, layouts) -> TableResolution:
    products = {page: _page_product_context(text) for page, text in pages.items()}
    blocked = set()
    for page, text in pages.items():
        lines = [line.strip().lstrip("# ") for line in text.splitlines()
                 if line.strip() and not line.lstrip().startswith(("|", "<!--"))]
        # Unknown competing product headings, plant changes, and scenario sections
        # must not be crossed merely because their numeric columns look alike.
        if any(classify_context(line) == "plant" or re.search(r"\bscenario\b", line, re.I)
               for line in lines):
            blocked.add(page)
        if products[page] is None and any(
            _product_candidate(line, is_heading=True) for line in lines
        ):
            blocked.add(page)
    heights = {
        page: float(info.size.height)
        for page, info in (getattr(document, "pages", {}) or {}).items()
        if getattr(getattr(info, "size", None), "height", None)
    }
    return resolve_table_continuations(
        layouts, registry, page_products=products, blocked_pages=blocked, page_heights=heights
    )


def _native_heading_conflicts(text: str, product: str | None) -> bool:
    if classify_context(text) == "plant" or re.search(r"\bscenario\b", text, re.I):
        return True
    candidate = _product_candidate(text, is_heading=True)
    return bool(candidate and normalized_key(candidate[1]) != normalized_key(product))


def _write_debug(debug_dir: Path, pages: dict[int, str], extraction: DocumentExtraction) -> None:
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
    detected_catalog, detection_warnings = detect_profile(all_text)
    detected_profile = detected_catalog.rsplit("-ef", 1)[0] if detected_catalog else None
    profile_evidence = ["Initial PDF text"] if detected_catalog else []
    if options.profile == "auto":
        # A provisional catalog is only a recognition vocabulary, not a profile claim.
        catalog_profile = detected_catalog or "en15804-a2-ef30"
        warnings.extend(detection_warnings)
    else:
        catalog_profile = options.profile
        requested_family = "a2" if "-a2-" in catalog_profile else "a1"
        detected_family = "a2" if detected_catalog and "-a2-" in detected_catalog else "a1"
        if detected_catalog and requested_family != detected_family:
            warnings.append(
                f"Requested {catalog_profile}, but PDF labels look like {detected_catalog}."
            )
    registry = IndicatorRegistry(catalog_profile)

    layouts = [
        build_table_layout(table, index)
        for index, table in enumerate(getattr(document, "tables", []) or [])
    ]
    resolution = (
        _resolve_document_tables(document, pages, registry, layouts)
        if options.table_continuation else TableResolution()
    )
    if options.native_boundary_recovery and options.include_fallback and resolution.schemas:
        native = recover_orphan_rows(
            source, layouts, resolution.schemas, registry,
            {page: float(info.size.height)
             for page, info in (getattr(document, "pages", {}) or {}).items()
             if getattr(getattr(info, "size", None), "height", None)},
            heading_conflicts=_native_heading_conflicts,
        )
        if native.layouts:
            layouts.extend(native.layouts)
            resolution = _resolve_document_tables(document, pages, registry, layouts)
            resolution.native_layouts = native.layouts
        resolution.diagnostics.extend(native.diagnostics)
    results = _extract_document_results(document, pages, registry, options.include_fallback, resolution)
    unmatched = find_unmatched_indicators_in_document(document, registry)
    initial_quality = assess_extraction_quality(results, registry, unmatched)
    fallback_names: list[str] = ["native_boundary_recovery"] if resolution.native_layouts else []
    fallback_added_results = sum(result.source == "native_pdf_text" for result in results)
    if options.ocr == "auto" and results and initial_quality.fallback_reasons:
        fallback_names.append("suggested_table_recovery")
        recovered = _recover_incomplete_tables(
            document,
            pages,
            registry,
            unmatched,
            initial_quality.missing_catalog_indicators,
            resolution,
        )
        results, added = _merge_novel_results(results, recovered)
        fallback_added_results += added

    # The split-table parser assumes numeric columns are product variants and assigns
    # A1-A3. Keep it as the last resort for documents with no structured result cells.
    if options.ocr == "auto" and not results:
        fallback = TargetedSplitTableOcrFallback()
        fallback_names.append(fallback.name)
        fallback_output = fallback.extract(
            DocumentFallbackRequest(
                source_pdf=source,
                catalog_profile=catalog_profile,
                page_markdown=pages,
                current_results=tuple(results),
                unmatched_indicators=tuple(unmatched),
                missing_indicator_codes=initial_quality.missing_impact_indicators,
                auto_profile=options.profile == "auto",
            ),
            registry,
        )
        layouts.extend(fallback_output.layouts)
        if options.profile == "auto":
            detected_catalog = fallback_output.resolved_profile
            detected_profile = detected_catalog.rsplit("-ef", 1)[0] if detected_catalog else None
            if detected_catalog:
                catalog_profile = detected_catalog
                registry = IndicatorRegistry(catalog_profile)
                profile_evidence.append(
                    "Profile re-evaluated using PDF text and OCR indicator labels"
                )
        all_text += "\n" + fallback_output.profile_text
        if options.profile == "auto":
            warnings = [w for w in warnings if w not in detection_warnings]
        warnings.extend(fallback_output.warnings)
        unmatched.extend(fallback_output.unmatched_indicators)
        results, added = _merge_novel_results(results, fallback_output.results)
        fallback_added_results += added
    if options.profile == "auto" and detected_profile is None:
        common = {d.code for d in registry.common_definitions}
        results = [r for r in results if r.indicator.code in common]
        warnings.append("Impact mapping withheld because the EN 15804 profile remains unresolved.")
    unmatched = _deduplicate_unmatched(unmatched, results)
    final_quality = assess_extraction_quality(results, registry, unmatched)
    diagnostics = build_diagnostics(
        initial_quality,
        final_quality,
        fallback_names=fallback_names,
        fallback_added_results=fallback_added_results,
    )
    if not results:
        warnings.append("No ILCD+EPD indicators were extracted.")

    _attach_table_links(results, resolution)
    product_contexts = attach_context_ids(results, layouts, link_pages=options.table_continuation)
    links = {link.link_id: link for link in resolution.links}
    for context in product_contexts:
        associated = {
            link_id for result in results for value in result.values
            if (value.product_context_id or result.product_context_id) == context.context_id
            for link_id in value.table_link_ids
        }
        context.evidence.extend(
            f"{link_id}: {' '.join(links[link_id].evidence)}" for link_id in sorted(associated)
        )
    extraction = DocumentExtraction(
        layouts=layouts,
        table_schemas=list(resolution.schemas.values()),
        table_links=resolution.links,
        table_link_diagnostics=resolution.diagnostics,
        layout_fingerprint=layout_fingerprint(layouts),
        pdf_sha256=hashlib.sha256(source.read_bytes()).hexdigest() if source.is_file() else None,
        product_contexts=product_contexts,
        source_pdf=str(source),
        extraction_features={
            "include_fallback": options.include_fallback,
            "table_continuation": options.table_continuation,
            "native_boundary_recovery": (
                options.native_boundary_recovery and options.table_continuation and options.include_fallback
            ),
        },
        requested_profile=options.profile,
        detected_profile=detected_profile,
        catalog_profile=catalog_profile,
        profile_evidence=profile_evidence,
        results=results,
        published_indicator_codes=_published_indicator_codes(
            all_text, registry, results, unmatched
        ),
        unmatched_indicators=unmatched,
        diagnostics=diagnostics,
        warnings=warnings,
    )
    if options.debug_dir:
        _write_debug(options.debug_dir, pages, extraction)
    return extraction
