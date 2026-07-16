"""Tolerance-aware comparison between digital EPD data and PDF extraction."""

import re
from decimal import Decimal, InvalidOperation

from epd_benchmark.models import (
    CellDiff,
    ExpectedValue,
    ExtractedCell,
    RecordEvaluation,
    SourceRecord,
    ToleranceConfig,
)
from epd_extractor.models import DocumentExtraction
from epd_extractor.normalization import normalize_text, normalized_key, units_compatible

ERROR_STATUSES = {
    "numeric_mismatch",
    "missing_extraction",
    "unexpected_extraction",
    "status_mismatch",
    "unit_mismatch",
}

NON_DENOMINATOR_STATUSES = {"represented_by_aggregate"}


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


def _can_apply_rounding_tolerance(expected: Decimal, extracted: Decimal) -> bool:
    """Do not let display rounding turn a reported zero into a non-zero match."""

    return expected != 0 and extracted != 0 and (expected > 0) == (extracted > 0)


def flatten_extraction(extraction: DocumentExtraction) -> list[ExtractedCell]:
    """Flatten indicator occurrences while retaining table/page provenance."""

    cells: list[ExtractedCell] = []
    for result in extraction.results:
        for item in result.values:
            cells.append(
                ExtractedCell(
                    indicator_code=result.indicator.code,
                    module=item.module,
                    scenario=item.scenario,
                    group=item.group,
                    product=item.product or result.product,
                    unit=result.raw_unit or result.indicator.unit,
                    value=_decimal_from_raw(item.raw_value, item.value),
                    status=item.status,
                    raw_value=item.raw_value,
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
) -> CellDiff:
    if not candidates:
        return CellDiff(
            indicator_code=expected.indicator_code,
            module=expected.module,
            scenario=expected.scenario,
            status="missing_extraction",
            expected_value=expected.value,
            expected_status=expected.status,
            expected_raw=expected.raw_value,
            message="The digital dataset contains this cell, but no PDF value was extracted.",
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
        "confidence": selected.confidence,
        "comparison_basis": (
            f"sum({', '.join(selected.derived_from)})"
            if selected.derived_from
            else "direct"
        ),
    }
    if expected.unit and selected.unit and not units_compatible(selected.unit, expected.unit):
        return CellDiff(
            **base,
            status="unit_mismatch",
            message=(
                f"Database unit {expected.unit!r} is incompatible with "
                f"PDF unit {selected.unit!r}."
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
    relative_error = (
        absolute_error / abs(expected.value) if expected.value != 0 else None
    )
    thresholds = [tolerance.absolute, tolerance.relative * abs(expected.value)]
    rounding_suppressed = tolerance.use_pdf_rounding and not _can_apply_rounding_tolerance(
        expected.value, selected.value
    )
    if tolerance.use_pdf_rounding and not rounding_suppressed:
        thresholds.append(_rounding_tolerance(selected.raw_value))
    applied_tolerance = max(thresholds)
    if absolute_error == 0:
        status = "match_exact"
    elif absolute_error <= applied_tolerance:
        status = "match_within_tolerance"
    else:
        status = "numeric_mismatch"
    return CellDiff(
        **base,
        status=status,
        absolute_error=absolute_error,
        relative_error=relative_error,
        applied_tolerance=applied_tolerance,
        message=(
            "PDF rounding tolerance was not applied because the comparison crosses zero."
            if rounding_suppressed and absolute_error != 0
            else None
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


def _product_score(record_name: str, product: str) -> float:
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
        return 0.0
    return len(record_tokens & product_tokens) / len(record_tokens)


def _align_product(
    record: SourceRecord, cells: list[ExtractedCell]
) -> tuple[list[ExtractedCell], str | None, str | None]:
    products = sorted({cell.product for cell in cells if cell.product})
    if len(products) <= 1:
        return cells, products[0] if products else None, None
    ranked = sorted(
        ((_product_score(record.name, product), product) for product in products),
        reverse=True,
    )
    best_score, selected = ranked[0]
    second_score = ranked[1][0]
    if best_score < 0.35 or best_score == second_score:
        choices = ", ".join(repr(product) for product in products)
        return (
            [],
            None,
            f"Could not uniquely align record {record.name!r} to PDF product contexts: {choices}.",
        )
    return [cell for cell in cells if cell.product == selected], selected, None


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
) -> RecordEvaluation:
    """Compare all expected cells and identify extracted keys absent from the source."""

    extracted_cells, selected_product, alignment_error = _align_product(
        record, flatten_extraction(extraction)
    )
    combined_warnings = list(warnings or []) + extraction.warnings
    if alignment_error:
        return RecordEvaluation(
            record=record,
            status="alignment_failed",
            pdf_path=pdf_path,
            pdf_sha256=pdf_sha256,
            extraction_path=extraction_path,
            extraction=extraction,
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
    for expected in prepared_expected:
        candidates = [
            cell
            for cell in extracted_cells
            if cell.indicator_code == expected.indicator_code
            and cell.module == expected.module
            and (expected.scenario is None or cell.scenario == expected.scenario)
        ]
        diffs.append(_compare_cell(expected, candidates, tolerance))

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
                confidence=selected.confidence,
                comparison_basis=(
                    f"sum({', '.join(selected.derived_from)})"
                    if selected.derived_from
                    else "direct"
                ),
                message=(
                    "The PDF extraction contains a key absent from the normalized "
                    "digital record."
                ),
            )
        )

    return RecordEvaluation(
        record=record,
        status="evaluated",
        pdf_path=pdf_path,
        pdf_sha256=pdf_sha256,
        extraction_path=extraction_path,
        expected_count=len(prepared_expected),
        diff_count=len(diffs),
        error_count=sum(diff.status in ERROR_STATUSES for diff in diffs),
        ambiguous_count=sum(diff.alignment_ambiguous for diff in diffs),
        extraction=extraction,
        diffs=sorted(diffs, key=lambda item: (item.indicator_code, item.module)),
        warnings=combined_warnings,
    )
