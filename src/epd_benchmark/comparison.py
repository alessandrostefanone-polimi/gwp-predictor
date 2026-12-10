"""Tolerance-aware comparison between digital EPD data and PDF extraction."""

import re
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Callable
from urllib.parse import unquote, urlparse

from epd_benchmark.models import (
    AdjudicationAttempt,
    CellDiff,
    ExpectedValue,
    ExtractedCell,
    ProductAlignment,
    ProductAlignmentCandidate,
    RecordEvaluation,
    SourceRecord,
    ToleranceConfig,
)
from epd_extractor.models import DocumentExtraction
from epd_extractor.normalization import normalize_text, normalized_key, units_compatible
from epd_extractor.product_context import (
    classify_context,
    clean_product_label,
    complete_product_label,
)

ProductAdjudicator = Callable[[SourceRecord, tuple[ProductAlignmentCandidate, ...]], str | None]

ERROR_STATUSES = {
    "missing_extraction",
    "status_mismatch",
    "unit_mismatch",
}
INCONSISTENCY_STATUSES = {"numeric_mismatch"}

NON_DENOMINATOR_STATUSES = {
    "represented_by_aggregate",
    "not_published",
    "rounding_ambiguous",
}


def _number_text(raw: str | None) -> str | None:
    if not raw:
        return None
    compact = raw.replace(" ", "").replace("−", "-")
    match = re.search(r"[-+]?\d[\d.,]*(?:[eE][-+]?\d+)?", compact)
    if not match:
        return None
    number = match.group(0).rstrip(".,")
    exponent_match = re.search(r"[eE][-+]?\d+$", number)
    exponent = exponent_match.group(0) if exponent_match else ""
    mantissa = number[: exponent_match.start()] if exponent_match else number
    if "," in mantissa and "." in mantissa:
        decimal_mark = "," if mantissa.rfind(",") > mantissa.rfind(".") else "."
        thousands_mark = "." if decimal_mark == "," else ","
        mantissa = mantissa.replace(thousands_mark, "").replace(decimal_mark, ".")
    elif "," in mantissa:
        mantissa = mantissa.replace(",", ".")
    return mantissa + exponent


def _decimal_from_raw(raw: str | None, fallback: float | None) -> Decimal | None:
    number = _number_text(raw)
    try:
        return Decimal(number) if number is not None else Decimal(str(fallback))
    except (InvalidOperation, TypeError):
        return None


def _rounding_tolerance(raw: str | None) -> Decimal:
    number = _number_text(raw)
    if number is None:
        return Decimal(0)
    try:
        exponent = Decimal(number).as_tuple().exponent
    except InvalidOperation:
        return Decimal(0)
    return Decimal(1).scaleb(exponent) / 2


def _rounding_crosses_zero(expected: Decimal, extracted: Decimal) -> bool:
    """Return whether a rounded interval would cross zero or change sign."""

    if expected == 0 or extracted == 0:
        return expected != extracted
    return (expected > 0) != (extracted > 0)


def flatten_extraction(extraction: DocumentExtraction) -> list[ExtractedCell]:
    """Flatten indicator occurrences while retaining table/page provenance."""

    contexts = {c.context_id: c for c in extraction.product_contexts}
    cells: list[ExtractedCell] = []
    for result in extraction.results:
        for item in result.values:
            identity = item.product_context_id or result.product_context_id
            context = contexts.get(identity)
            label = context.label if context else item.product or result.product
            cells.append(
                ExtractedCell(
                    indicator_code=result.indicator.code,
                    module=item.module,
                    scenario=item.scenario,
                    group=item.group,
                    product=label,
                    product_context_id=identity,
                    context_kind=(
                        context.kind if context else classify_context(label, product_position=True)
                    ),
                    slot_id=item.slot_id,
                    source_cell_ids=item.source_cell_ids,
                    inherited_header_cell_ids=item.inherited_header_cell_ids,
                    table_link_ids=item.table_link_ids,
                    unit=result.raw_unit or result.indicator.unit,
                    value=(
                        None
                        if item.ocr_verification and item.ocr_verification.status == "uncertain"
                        else _decimal_from_raw(
                            item.ocr_verification.selected_text
                            if item.ocr_verification
                            else item.raw_value,
                            item.value,
                        )
                    ),
                    status=item.status,
                    raw_value=(
                        item.ocr_verification.selected_text
                        if item.ocr_verification and item.ocr_verification.selected_text
                        else item.raw_value
                    ),
                    ocr_verification=item.ocr_verification,
                    page_no=result.page_no,
                    table_index=result.table_index,
                    orientation=result.orientation,
                    confidence=result.confidence,
                )
            )
    return cells


def _candidate_key(expected: ExpectedValue, candidate: ExtractedCell) -> tuple:
    unit_penalty = int(
        bool(expected.unit and candidate.unit)
        and not units_compatible(candidate.unit, expected.unit)
    )
    status_penalty = int(candidate.status != expected.status)
    # Expected numeric values must never decide which product/table occurrence is selected.
    return (
        unit_penalty,
        status_penalty,
        -candidate.confidence,
        candidate.page_no,
        candidate.table_index if candidate.table_index is not None else -1,
    )


def _compare_cell(
    expected: ExpectedValue,
    candidates: list[ExtractedCell],
    tolerance: ToleranceConfig,
    *,
    publication_known: bool = False,
    published_indicator_codes: set[str] | None = None,
    explicitly_absent_indicator_codes: set[str] | None = None,
) -> CellDiff:
    if not candidates:
        if expected.indicator_code in (explicitly_absent_indicator_codes or set()):
            return CellDiff(
                indicator_code=expected.indicator_code,
                module=expected.module,
                scenario=expected.scenario,
                status="not_published",
                expected_value=expected.value,
                expected_status=expected.status,
                expected_raw=expected.raw_value,
                message=(
                    "Explicit document evidence establishes that this indicator is not published."
                ),
            )
        return CellDiff(
            indicator_code=expected.indicator_code,
            module=expected.module,
            scenario=expected.scenario,
            status=(
                "publication_unknown"
                if publication_known
                and expected.indicator_code not in (published_indicator_codes or set())
                else "missing_extraction"
            ),
            expected_value=expected.value,
            expected_status=expected.status,
            expected_raw=expected.raw_value,
            message="No PDF value was extracted. Lack of recognition does not establish absence from the PDF.",
        )

    selected = min(candidates, key=lambda candidate: _candidate_key(expected, candidate))
    base = {
        "indicator_code": expected.indicator_code,
        "module": expected.module,
        "scenario": expected.scenario,
        "expected_value": expected.value,
        "expected_status": expected.status,
        "expected_raw": expected.raw_value,
        "extracted_value": selected.value,
        "extracted_status": selected.status,
        "extracted_raw": selected.raw_value,
        "candidate_count": len(candidates),
        "alignment_ambiguous": len(candidates) > 1,
        "page_no": selected.page_no,
        "table_index": selected.table_index,
        "orientation": selected.orientation,
        "group": selected.group,
        "product": selected.product,
        "product_context_id": selected.product_context_id,
        "slot_id": selected.slot_id,
        "source_cell_ids": selected.source_cell_ids,
        "inherited_header_cell_ids": selected.inherited_header_cell_ids,
        "table_link_ids": selected.table_link_ids,
        "confidence": selected.confidence,
        "ocr_verification": selected.ocr_verification,
        "comparison_basis": (
            f"sum({', '.join(selected.derived_from)})" if selected.derived_from else "direct"
        ),
    }
    if selected.ocr_verification and selected.ocr_verification.status == "uncertain":
        return CellDiff(**base, status="uncertain_ocr", message=selected.ocr_verification.reason)
    if expected.unit and selected.unit and not units_compatible(selected.unit, expected.unit):
        return CellDiff(
            **base,
            status="unit_mismatch",
            message=(
                f"Database unit {expected.unit!r} is incompatible with PDF unit {selected.unit!r}."
            ),
        )
    if expected.status != "value" or selected.status != "value":
        if expected.status == selected.status:
            return CellDiff(**base, status="match_status")
        return CellDiff(
            **base,
            status="status_mismatch",
            message=f"Expected status {expected.status}, extracted {selected.status}.",
        )
    if expected.value is None or selected.value is None:
        return CellDiff(
            **base,
            status="status_mismatch",
            message="One side is numeric while the other side has no numeric value.",
        )

    absolute_error = abs(selected.value - expected.value)
    relative_error = absolute_error / abs(expected.value) if expected.value != 0 else None
    base_tolerance = max(tolerance.absolute, tolerance.relative * abs(expected.value))
    rounding_tolerance = (
        _rounding_tolerance(selected.raw_value) if tolerance.use_pdf_rounding else Decimal(0)
    )
    applied_tolerance = max(base_tolerance, rounding_tolerance)
    if absolute_error == 0:
        status = "match_exact"
    elif absolute_error <= base_tolerance:
        status = "match_within_tolerance"
    elif absolute_error <= rounding_tolerance and _rounding_crosses_zero(
        expected.value, selected.value
    ):
        status = "rounding_ambiguous"
    elif absolute_error <= rounding_tolerance:
        status = "match_within_tolerance"
    else:
        status = "numeric_mismatch"
    return CellDiff(
        **base,
        status=status,
        verification_state="unverified" if status == "numeric_mismatch" else None,
        absolute_error=absolute_error,
        relative_error=relative_error,
        applied_tolerance=applied_tolerance,
        message=(
            "The PDF's displayed precision cannot distinguish this value from zero."
            if status == "rounding_ambiguous"
            else (
                "Unverified numeric difference: extracted and digital values differ beyond "
                "tolerance. Verify transcription, identity, and revisions before assigning a cause."
                if status == "numeric_mismatch"
                else None
            )
        ),
    )


_PRODUCT_STOP_WORDS = {
    "product",
    "prodotto",
    "type",
    "tipo",
    "model",
    "modello",
    "variant",
    "variante",
    "environmental",
    "declaration",
    "epd",
}


def _product_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z]+|\d+(?:[.,]\d+)?", normalize_text(value).casefold())
        if token not in _PRODUCT_STOP_WORDS and len(token) > 1
    }


def _variant_signatures(value: str) -> set[str]:
    return {
        re.sub(r"\s+", "", match).replace(",", ".").casefold()
        for match in re.findall(
            r"\d+\s*[xÃ—]\s*\d+(?:\s*[xÃ—]\s*\d+(?:[.,]\d+)?)?",
            normalize_text(value),
            re.IGNORECASE,
        )
    }


def _product_similarity(record_name: str, product: str) -> float:
    """Score two product labels without consulting any environmental values."""

    product = clean_product_label(product)
    if not complete_product_label(product):
        return 0.0
    record_key = normalized_key(record_name)
    product_key = normalized_key(product)
    if product_key and (product_key in record_key or record_key in product_key):
        return 1.0
    record_variants = _variant_signatures(record_name)
    product_variants = _variant_signatures(product)
    if record_variants and product_variants and record_variants & product_variants:
        return 0.95
    record_tokens = _product_tokens(record_name)
    product_tokens = _product_tokens(product)
    if not record_tokens or not product_tokens:
        return SequenceMatcher(None, record_key, product_key).ratio() * 0.75
    overlap = len(record_tokens & product_tokens)
    precision = overlap / len(product_tokens)
    recall = overlap / len(record_tokens)
    token_f1 = 2 * precision * recall / (precision + recall) if overlap else 0.0
    character_score = SequenceMatcher(None, record_key, product_key).ratio()
    return min(1.0, max(character_score * 0.82, 0.58 * token_f1 + 0.42 * character_score))


def _record_identity_hints(record: SourceRecord) -> list[tuple[str, float, str]]:
    """Return weighted textual identity evidence available before comparison."""

    hints: list[tuple[str, float, str]] = [(record.name, 1.0, "record.name")]
    if record.reference_product:
        hints.append((record.reference_product, 0.98, "record.reference_product"))
    hints.extend((name, 0.92, "record.product_names") for name in record.product_names)
    if record.manufacturer:
        hints.append((record.manufacturer, 0.45, "record.manufacturer"))
    if record.geography:
        hints.append((record.geography, 0.35, "record.geography"))
    if record.pdf_url:
        filename = unquote(PurePosixPath(urlparse(record.pdf_url).path).stem)
        pdf_hint = re.sub(r"[_\-]+", " ", filename)
        if pdf_hint:
            hints.append((pdf_hint, 0.68, "record.pdf_filename"))
    unique: dict[tuple[str, str], tuple[str, float, str]] = {}
    for text, weight, source in hints:
        if text and normalized_key(text):
            unique[(normalized_key(text), source)] = (text, weight, source)
    return list(unique.values())


def _cell_context_id(cell: ExtractedCell) -> str:
    if cell.product_context_id:
        return cell.product_context_id
    # Legacy artifacts have no geometry IDs; scope equal labels to their source table.
    scope = f"{cell.page_no}:{cell.table_index}:{normalized_key(cell.product)}"
    return f"product-{sha256(scope.encode()).hexdigest()[:12]}"


def _product_contexts(cells: list[ExtractedCell]) -> list[ProductAlignmentCandidate]:
    grouped: dict[str, list[ExtractedCell]] = {}
    for cell in cells:
        if cell.product:
            grouped.setdefault(_cell_context_id(cell), []).append(cell)
    contexts: list[ProductAlignmentCandidate] = []
    for identity, occurrences in sorted(grouped.items()):
        labels: dict[str, int] = {}
        for cell in occurrences:
            if cell.product:
                labels[cell.product] = labels.get(cell.product, 0) + 1
        product = max(labels, key=lambda label: (labels[label], len(label), label.casefold()))
        contexts.append(
            ProductAlignmentCandidate(
                context_id=identity,
                context_kind=(
                    occurrences[0].context_kind
                    if len({c.context_kind for c in occurrences}) == 1
                    else "unknown"
                ),
                product=product,
                normalized_product=normalized_key(product),
                score=0,
                page_numbers=sorted({cell.page_no for cell in occurrences}),
                table_indexes=sorted(
                    {cell.table_index for cell in occurrences if cell.table_index is not None}
                ),
                confidence=max(cell.confidence for cell in occurrences),
            )
        )
    return contexts


def _rank_product_contexts(
    record: SourceRecord, contexts: list[ProductAlignmentCandidate]
) -> list[ProductAlignmentCandidate]:
    hints = _record_identity_hints(record)
    ranked: list[ProductAlignmentCandidate] = []
    for context in contexts:
        evidence: list[tuple[float, str]] = []
        for hint, weight, source in hints:
            raw_score = _product_similarity(hint, context.product)
            weighted_score = raw_score * weight
            if raw_score >= 0.35:
                evidence.append((weighted_score, f"{source}={raw_score:.3f}"))
        evidence.sort(reverse=True)
        best = evidence[0][0] if evidence else 0.0
        primary_names = [record.name, record.reference_product or ""]
        identity_supported = any(
            _product_similarity(name, context.product) >= 0.35
            and bool(_product_tokens(name) & _product_tokens(context.product))
            and not (
                _variant_signatures(name)
                and _variant_signatures(context.product)
                and not _variant_signatures(name) & _variant_signatures(context.product)
            )
            for name in primary_names
        )
        ranked.append(
            context.model_copy(
                update={
                    # Repeated or descriptive metadata fields are not independent votes.
                    # The strongest identity source decides the score; all evidence remains
                    # available for deterministic auditing and optional adjudication.
                    "score": best,
                    "identity_supported": identity_supported,
                    "evidence": [item[1] for item in evidence],
                }
            )
        )
    return sorted(ranked, key=lambda item: (-item.score, item.product.casefold()))


def _has_unresolved_contexts(cells: list[ExtractedCell]) -> bool:
    """Detect repeated indicator keys that require product/table segmentation."""

    locations: dict[tuple[str, str, str | None], set[tuple[int, int | None]]] = {}
    for cell in cells:
        key = (cell.indicator_code, cell.module, cell.scenario)
        locations.setdefault(key, set()).add((cell.page_no, cell.table_index))
    return any(len(items) > 1 for items in locations.values())


def _align_product(
    record: SourceRecord,
    cells: list[ExtractedCell],
    adjudicator: ProductAdjudicator | None = None,
) -> tuple[list[ExtractedCell], str | None, str | None, ProductAlignment]:
    contexts = _product_contexts(cells)
    if not contexts:
        if _has_unresolved_contexts(cells):
            reason = (
                "Repeated indicator/module keys occur in multiple PDF tables, but no "
                "product contexts could be identified."
            )
            return (
                [],
                None,
                f"Could not safely segment product contexts for record {record.name!r}.",
                ProductAlignment(
                    method="failed",
                    reason=reason,
                    adjudication=AdjudicationAttempt(status="no_eligible_candidates"),
                ),
            )
        return (
            cells,
            None,
            None,
            ProductAlignment(method="none", adjudication=AdjudicationAttempt(status="not_needed")),
        )

    ranked = _rank_product_contexts(record, contexts)
    eligible = tuple(
        item for item in ranked if item.context_kind == "product" and item.identity_supported
    )
    pool = eligible or tuple(ranked)
    best = pool[0]
    margin = best.score - pool[1].score if len(pool) > 1 else best.score
    method = "single" if len(ranked) == 1 else "deterministic"
    selected = (
        best
        if best.context_kind == "product"
        and best.identity_supported
        and best.score >= 0.50
        and (len(pool) == 1 or margin >= 0.06)
        else None
    )
    attempt = AdjudicationAttempt(status="not_needed")
    if selected is None:
        attempt = AdjudicationAttempt(
            status="no_eligible_candidates" if not eligible else "disabled"
        )
    if selected is None and adjudicator is not None:
        if eligible and hasattr(adjudicator, "adjudicate"):
            attempt = adjudicator.adjudicate(record, eligible)
            selected_id = attempt.selected_context_id
        elif eligible:
            selected_id = adjudicator(record, eligible)
            attempt = AdjudicationAttempt(
                status="selected" if selected_id else "abstained", selected_context_id=selected_id
            )
        else:
            selected_id = None
        selected = next((item for item in eligible if item.context_id == selected_id), None)
        method = "adjudicated"
    if selected is None:
        choices = ", ".join(f"{item.product!r} ({item.score:.3f})" for item in ranked)
        reason = (
            f"Best product score {best.score:.3f} with margin {margin:.3f} did not meet "
            "the identity/type and conservative alignment requirements."
        )
        return (
            [],
            None,
            f"Could not uniquely align record {record.name!r} to PDF product contexts: {choices}.",
            ProductAlignment(
                method="failed",
                score=best.score,
                margin=margin,
                candidates=ranked,
                reason=reason,
                adjudication=attempt,
            ),
        )
    return (
        [cell for cell in cells if _cell_context_id(cell) == selected.context_id],
        selected.product,
        None,
        ProductAlignment(
            method=method,
            selected_context_id=selected.context_id,
            selected_product=selected.product,
            score=selected.score,
            margin=margin,
            candidates=ranked,
            adjudication=attempt,
            reason=(
                "Selected from non-numeric record and PDF identity evidence."
                if method in {"single", "deterministic"}
                else "Selected by a value-free product adjudicator after deterministic abstention."
            ),
        ),
    )


def _values_agree_for_diagnosis(
    expected: Decimal, extracted: Decimal, extracted_raw: str | None, tolerance: ToleranceConfig
) -> bool:
    threshold = max(tolerance.absolute, tolerance.relative * abs(expected))
    if tolerance.use_pdf_rounding:
        threshold = max(threshold, _rounding_tolerance(extracted_raw))
    return abs(extracted - expected) <= threshold


def _annotate_numeric_inconsistencies(
    record: SourceRecord, diffs: list[CellDiff], tolerance: ToleranceConfig
) -> list[CellDiff]:
    """Explain likely cross-indicator permutations without changing any comparison."""

    mismatches = [diff for diff in diffs if diff.status == "numeric_mismatch"]
    annotated: list[CellDiff] = []
    for diff in diffs:
        if diff.status != "numeric_mismatch":
            annotated.append(diff)
            continue
        related = []
        if diff.extracted_value not in (None, 0):
            related = [
                other
                for other in mismatches
                if other is not diff
                and other.indicator_code != diff.indicator_code
                and other.module == diff.module
                and other.scenario == diff.scenario
                and other.expected_value not in (None, 0)
                and _values_agree_for_diagnosis(
                    other.expected_value,
                    diff.extracted_value,
                    diff.extracted_raw,
                    tolerance,
                )
            ]
        if len(related) == 1:
            candidate = related[0]
            annotated.append(
                diff.model_copy(
                    update={
                        "inconsistency_kind": "possible_indicator_permutation",
                        "related_indicator_code": candidate.indicator_code,
                        "message": (
                            "The PDF value disagrees with this database indicator but agrees "
                            f"with database indicator {candidate.indicator_code!r} for the same "
                            "module. The mismatch is retained; review the published table, "
                            "database mapping, and revision history."
                        ),
                    }
                )
            )
            continue
        kind = (
            "record_pdf_revision_mismatch"
            if record.revision_match is False
            else "unresolved_numeric_disagreement"
        )
        annotated.append(diff.model_copy(update={"inconsistency_kind": kind}))
    return annotated


def _module_components(module: str) -> tuple[str, ...]:
    match = re.fullmatch(r"([ABC])(\d)-\1(\d)", module)
    if not match:
        return ()
    family, start, end = match.groups()
    return tuple(f"{family}{number}" for number in range(int(start), int(end) + 1))


def _expected_aggregate(
    aggregate_module: str, components: list[ExpectedValue]
) -> ExpectedValue | None:
    if not components or any(item.status != "value" or item.value is None for item in components):
        return None
    first = components[0]
    if any(
        first.unit and item.unit and not units_compatible(first.unit, item.unit)
        for item in components[1:]
    ):
        return None
    total = sum((item.value for item in components if item.value is not None), Decimal(0))
    return ExpectedValue(
        indicator_code=first.indicator_code,
        indicator_uuid=first.indicator_uuid,
        raw_indicator=first.raw_indicator,
        module=aggregate_module,
        scenario=first.scenario,
        unit=first.unit,
        value=total,
        status="value",
        raw_value=f"sum({', '.join(item.raw_value for item in components)})",
    )


def _reconcile_expected_aggregates(
    expected_values: list[ExpectedValue], extracted_cells: list[ExtractedCell]
) -> tuple[list[ExpectedValue], list[CellDiff]]:
    """Aggregate detailed database modules when the PDF publishes only a total."""

    prepared = list(expected_values)
    represented: list[CellDiff] = []
    extracted_aggregates = {
        (cell.indicator_code, cell.module, cell.scenario)
        for cell in extracted_cells
        if _module_components(cell.module)
    }
    for indicator, aggregate_module, scenario in sorted(extracted_aggregates):
        if any(
            item.indicator_code == indicator
            and item.module == aggregate_module
            and item.scenario == scenario
            for item in prepared
        ):
            continue
        component_modules = _module_components(aggregate_module)
        components = [
            item
            for module in component_modules
            for item in prepared
            if item.indicator_code == indicator
            and item.module == module
            and item.scenario == scenario
        ]
        if len(components) != len(component_modules):
            continue
        aggregate = _expected_aggregate(aggregate_module, components)
        if aggregate is None:
            continue
        component_ids = {id(item) for item in components}
        prepared = [item for item in prepared if id(item) not in component_ids]
        prepared.append(aggregate)
        represented.extend(
            CellDiff(
                indicator_code=item.indicator_code,
                module=item.module,
                scenario=item.scenario,
                status="represented_by_aggregate",
                expected_value=item.value,
                expected_status=item.status,
                expected_raw=item.raw_value,
                comparison_basis=f"represented by {aggregate_module}",
                message=f"Compared as part of the database sum for {aggregate_module}.",
            )
            for item in components
        )
    return prepared, represented


def _reconcile_extracted_aggregates(
    expected_values: list[ExpectedValue], extracted_cells: list[ExtractedCell]
) -> tuple[list[ExtractedCell], set[tuple[str, str, str | None]]]:
    """Aggregate detailed PDF modules when the database publishes only a total."""

    prepared = list(extracted_cells)
    suppressed: set[tuple[str, str, str | None]] = set()
    for expected in expected_values:
        components = _module_components(expected.module)
        if not components:
            continue
        direct = [
            cell
            for cell in prepared
            if cell.indicator_code == expected.indicator_code
            and cell.module == expected.module
            and (expected.scenario is None or cell.scenario == expected.scenario)
        ]
        if direct:
            continue
        selected: list[ExtractedCell] = []
        for module in components:
            candidates = [
                cell
                for cell in prepared
                if cell.indicator_code == expected.indicator_code
                and cell.module == module
                and (expected.scenario is None or cell.scenario == expected.scenario)
            ]
            if not candidates:
                selected = []
                break
            selected.append(min(candidates, key=lambda cell: _candidate_key(expected, cell)))
        if not selected or any(cell.status != "value" or cell.value is None for cell in selected):
            continue
        if any(
            expected.unit and cell.unit and not units_compatible(cell.unit, expected.unit)
            for cell in selected
        ):
            continue
        total = sum((cell.value for cell in selected if cell.value is not None), Decimal(0))
        products = {cell.product for cell in selected if cell.product}
        prepared.append(
            ExtractedCell(
                indicator_code=expected.indicator_code,
                module=expected.module,
                scenario=expected.scenario,
                product=products.pop() if len(products) == 1 else None,
                product_context_id=selected[0].product_context_id,
                context_kind=selected[0].context_kind,
                source_cell_ids=sorted({cid for cell in selected for cid in cell.source_cell_ids}),
                inherited_header_cell_ids=sorted({
                    cid for cell in selected for cid in cell.inherited_header_cell_ids
                }),
                table_link_ids=sorted({lid for cell in selected for lid in cell.table_link_ids}),
                unit=selected[0].unit,
                value=total,
                status="value",
                raw_value=str(total),
                page_no=min(cell.page_no for cell in selected),
                table_index=(
                    selected[0].table_index
                    if len({cell.table_index for cell in selected}) == 1
                    else None
                ),
                orientation="derived_sum",
                confidence=min(cell.confidence for cell in selected),
                derived_from=list(components),
            )
        )
        suppressed.update(
            (expected.indicator_code, module, expected.scenario) for module in components
        )
    return prepared, suppressed


def compare_extraction(
    record: SourceRecord,
    expected_values: list[ExpectedValue],
    extraction: DocumentExtraction,
    tolerance: ToleranceConfig,
    *,
    pdf_path: str | None = None,
    pdf_sha256: str | None = None,
    extraction_path: str | None = None,
    warnings: list[str] | None = None,
    product_adjudicator: ProductAdjudicator | None = None,
) -> RecordEvaluation:
    """Compare all expected cells and identify extracted keys absent from the source."""

    extracted_cells, selected_product, alignment_error, product_alignment = _align_product(
        record, flatten_extraction(extraction), product_adjudicator
    )
    combined_warnings = list(warnings or []) + extraction.warnings
    if alignment_error:
        return RecordEvaluation(
            record=record,
            status="alignment_failed",
            evaluation_mode=extraction.evaluation_mode,
            pdf_path=pdf_path,
            pdf_sha256=pdf_sha256,
            extraction_path=extraction_path,
            extraction=extraction,
            product_alignment=product_alignment,
            warnings=combined_warnings,
            error=alignment_error,
        )
    if selected_product:
        combined_warnings.append(f"Aligned PDF product context: {selected_product!r}.")

    prepared_expected, represented_diffs = _reconcile_expected_aggregates(
        expected_values, extracted_cells
    )
    extracted_cells, suppressed_extracted_keys = _reconcile_extracted_aggregates(
        prepared_expected, extracted_cells
    )
    diffs: list[CellDiff] = list(represented_diffs)
    expected_keys = {
        (item.indicator_code, item.module, item.scenario)
        for item in expected_values + prepared_expected
    }
    publication_known = extraction.published_indicator_codes is not None
    published_indicator_codes = set(extraction.published_indicator_codes or [])
    for expected in prepared_expected:
        candidates = [
            cell
            for cell in extracted_cells
            if cell.indicator_code == expected.indicator_code
            and cell.module == expected.module
            and (expected.scenario is None or cell.scenario == expected.scenario)
        ]
        diffs.append(
            _compare_cell(
                expected,
                candidates,
                tolerance,
                publication_known=publication_known,
                published_indicator_codes=published_indicator_codes,
                explicitly_absent_indicator_codes=set(extraction.explicitly_absent_indicator_codes),
            )
        )

    extracted_by_key: dict[tuple[str, str, str | None], list[ExtractedCell]] = {}
    for cell in extracted_cells:
        key = (cell.indicator_code, cell.module, cell.scenario)
        extracted_by_key.setdefault(key, []).append(cell)
    for key, candidates in extracted_by_key.items():
        if (
            key in expected_keys
            or (key[0], key[1], None) in expected_keys
            or key in suppressed_extracted_keys
            or (key[0], key[1], None) in suppressed_extracted_keys
        ):
            continue
        selected = max(candidates, key=lambda item: item.confidence)
        diffs.append(
            CellDiff(
                indicator_code=selected.indicator_code,
                module=selected.module,
                scenario=selected.scenario,
                status="unexpected_extraction",
                extracted_value=selected.value,
                extracted_status=selected.status,
                extracted_raw=selected.raw_value,
                candidate_count=len(candidates),
                alignment_ambiguous=len(candidates) > 1,
                page_no=selected.page_no,
                table_index=selected.table_index,
                orientation=selected.orientation,
                group=selected.group,
                product=selected.product,
                product_context_id=selected.product_context_id,
                slot_id=selected.slot_id,
                source_cell_ids=selected.source_cell_ids,
                inherited_header_cell_ids=selected.inherited_header_cell_ids,
                table_link_ids=selected.table_link_ids,
                confidence=selected.confidence,
                comparison_basis=(
                    f"sum({', '.join(selected.derived_from)})"
                    if selected.derived_from
                    else "direct"
                ),
                message=(
                    "The PDF extraction contains a key absent from the normalized digital record."
                ),
            )
        )

    diffs = _annotate_numeric_inconsistencies(record, diffs, tolerance)
    return RecordEvaluation(
        record=record,
        status="evaluated",
        evaluation_mode=extraction.evaluation_mode,
        pdf_path=pdf_path,
        pdf_sha256=pdf_sha256,
        extraction_path=extraction_path,
        expected_count=len(prepared_expected),
        diff_count=len(diffs),
        error_count=sum(diff.status in ERROR_STATUSES for diff in diffs),
        inconsistency_count=sum(diff.status in INCONSISTENCY_STATUSES for diff in diffs),
        ambiguous_count=sum(diff.alignment_ambiguous for diff in diffs),
        product_alignment=product_alignment,
        extraction=extraction,
        diffs=sorted(diffs, key=lambda item: (item.indicator_code, item.module)),
        warnings=combined_warnings,
    )
