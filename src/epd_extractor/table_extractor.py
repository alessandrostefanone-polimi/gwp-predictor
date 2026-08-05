"""Orientation-independent extraction from Docling table cells."""

import re
from collections.abc import Iterable

from .indicators import IndicatorRegistry
from .models import IndicatorDefinition, IndicatorResult, ModuleValue, UnmatchedIndicator
from .normalization import (
    normalize_module,
    normalize_text,
    parse_epd_value,
    units_compatible,
)


def table_to_grid(table: object) -> list[list[str]]:
    """Expand Docling cells into a rectangular grid, including merged cells."""

    data = getattr(table, "data", None)
    cells = getattr(data, "table_cells", []) or []
    if not cells:
        return []
    row_count = max(getattr(data, "num_rows", 0), max(c.end_row_offset_idx for c in cells))
    col_count = max(getattr(data, "num_cols", 0), max(c.end_col_offset_idx for c in cells))
    grid = [["" for _ in range(col_count)] for _ in range(row_count)]
    for cell in cells:
        text = normalize_text(cell.text)
        for row_idx in range(cell.start_row_offset_idx, cell.end_row_offset_idx):
            for col_idx in range(cell.start_col_offset_idx, cell.end_col_offset_idx):
                if not grid[row_idx][col_idx]:
                    grid[row_idx][col_idx] = text
    return grid


def _header_parts(table: object, grid: list[list[str]], target_row: int, col_idx: int) -> list[str]:
    cells = getattr(getattr(table, "data", None), "table_cells", []) or []
    headers = sorted(
        (
            cell
            for cell in cells
            if getattr(cell, "column_header", False)
            and cell.start_row_offset_idx < target_row
            and cell.start_col_offset_idx <= col_idx < cell.end_col_offset_idx
        ),
        key=lambda cell: (cell.start_row_offset_idx, cell.start_col_offset_idx),
    )
    labels = [normalize_text(cell.text) for cell in headers]
    if not labels:
        labels = [grid[row][col_idx] for row in range(target_row) if grid[row][col_idx]]
    return list(dict.fromkeys(label for label in labels if label))


def _module_and_group(parts: Iterable[str]) -> tuple[str | None, str | None]:
    labels = list(parts)
    for index in range(len(labels) - 1, -1, -1):
        module = normalize_module(labels[index])
        if module:
            group_parts = labels[:index] + labels[index + 1 :]
            group = " / ".join(dict.fromkeys(group_parts)) or None
            return module, group
    return None, None


def _find_row_unit(row: list[str], definition: IndicatorDefinition) -> str | None:
    return next((cell for cell in row if units_compatible(cell, definition.unit)), None)


def _confidence(value_count: int, has_unit: bool) -> float:
    return min(0.99, 0.60 + (0.18 if has_unit else 0) + min(value_count, 10) * 0.02)


def _row_result(
    table: object,
    grid: list[list[str]],
    table_index: int,
    page_no: int,
    row_idx: int,
    label_col: int,
    raw_label: str,
    definition: IndicatorDefinition,
) -> IndicatorResult | None:
    row = grid[row_idx]
    raw_unit = _find_row_unit(row, definition)
    values: list[ModuleValue] = []
    for col_idx, raw_value in enumerate(row):
        if col_idx == label_col:
            continue
        module, group = _module_and_group(_header_parts(table, grid, row_idx, col_idx))
        if not module:
            continue
        parsed = parse_epd_value(raw_value)
        if parsed.status == "missing" and not parsed.raw:
            continue
        values.append(
            ModuleValue(
                module=module,
                group=group,
                product=group if _looks_like_product_label(group) else None,
                value=parsed.value,
                status=parsed.status,
                raw_value=parsed.raw,
            )
        )
    if not values:
        return None
    return IndicatorResult(
        indicator=definition,
        raw_label=raw_label,
        raw_unit=raw_unit,
        values=values,
        page_no=page_no,
        table_index=table_index,
        orientation="row",
        source="table",
        confidence=_confidence(len(values), raw_unit is not None),
    )


def _is_scenario_heading(text: str) -> bool:
    lowered = normalize_text(text).casefold()
    return bool(
        re.search(r"\bscenario\b|\bszenario\b", lowered)
        or any(token in lowered for token in ("landfill", "recycling", "re-use", "reuse"))
    )


def _looks_like_product_label(text: str | None) -> bool:
    """Recognize explicit product/variant headers without treating groups as products."""

    if not text:
        return False
    lowered = normalize_text(text).casefold()
    return bool(
        re.search(r"\b(product|prodotto|type|tipo|model|modello|variant|variante)\b", lowered)
        or re.search(r"\d+\s*[xÃ—]\s*\d+", lowered)
    )


def _row_product(row: list[str], indicator_col: int) -> str | None:
    """Find a product label on a module row in column-oriented tables."""

    return next(
        (
            cell
            for col_idx, cell in enumerate(row)
            if col_idx != indicator_col
            and not normalize_module(cell)
            and not _is_scenario_heading(cell)
            and _looks_like_product_label(cell)
        ),
        None,
    )


def _column_result(
    grid: list[list[str]],
    table_index: int,
    page_no: int,
    header_row: int,
    indicator_col: int,
    raw_label: str,
    definition: IndicatorDefinition,
) -> IndicatorResult | None:
    first_module_row = next(
        (
            row_idx
            for row_idx in range(header_row + 1, len(grid))
            if any(normalize_module(cell) for cell in grid[row_idx])
        ),
        None,
    )
    if first_module_row is None:
        return None
    raw_unit = next(
        (
            grid[row_idx][indicator_col]
            for row_idx in range(header_row + 1, first_module_row)
            if units_compatible(grid[row_idx][indicator_col], definition.unit)
        ),
        None,
    )
    if raw_unit is None and units_compatible(raw_label, definition.unit):
        raw_unit = raw_label
    # This guard rejects contribution tables whose cells are percentages.
    if raw_unit is None:
        return None

    values: list[ModuleValue] = []
    scenario: str | None = None
    for row_idx in range(first_module_row, len(grid)):
        row = grid[row_idx]
        module = next((module for cell in row if (module := normalize_module(cell))), None)
        if module is None:
            unique_text = list(dict.fromkeys(cell for cell in row if cell))
            if len(unique_text) == 1 and _is_scenario_heading(unique_text[0]):
                scenario = unique_text[0]
            continue
        parsed = parse_epd_value(row[indicator_col])
        if parsed.status == "missing" and not parsed.raw:
            continue
        values.append(
            ModuleValue(
                module=module,
                scenario=scenario,
                product=_row_product(row, indicator_col),
                value=parsed.value,
                status=parsed.status,
                raw_value=parsed.raw,
            )
        )
    if not values:
        return None
    return IndicatorResult(
        indicator=definition,
        raw_label=raw_label,
        raw_unit=raw_unit,
        values=values,
        page_no=page_no,
        table_index=table_index,
        orientation="column",
        source="table",
        confidence=_confidence(len(values), True),
    )


def _result_key(result: IndicatorResult) -> tuple:
    values = tuple(
        (item.module, item.scenario, item.group, item.value, item.status) for item in result.values
    )
    return (result.indicator.code, result.table_index, result.orientation, values)


def extract_indicators_from_table(
    table: object, table_index: int, registry: IndicatorRegistry
) -> list[IndicatorResult]:
    """Extract every catalog indicator from one table in either orientation."""

    grid = table_to_grid(table)
    if not grid:
        return []
    page_no = next((prov.page_no for prov in getattr(table, "prov", []) or []), 0)
    results: list[IndicatorResult] = []
    for row_idx, row in enumerate(grid):
        for col_idx, raw_label in enumerate(row):
            definition = registry.match(raw_label)
            if definition is None:
                continue
            row_result = _row_result(
                table, grid, table_index, page_no, row_idx, col_idx, raw_label, definition
            )
            column_result = _column_result(
                grid, table_index, page_no, row_idx, col_idx, raw_label, definition
            )
            candidates = [item for item in (row_result, column_result) if item is not None]
            if candidates:
                results.append(max(candidates, key=lambda item: (len(item.values), item.confidence)))
    deduplicated: dict[tuple, IndicatorResult] = {}
    for result in results:
        deduplicated[_result_key(result)] = result
    return list(deduplicated.values())


def extract_indicators_from_document(
    document: object, registry: IndicatorRegistry
) -> list[IndicatorResult]:
    """Extract catalog indicators from all structured document tables."""

    return [
        result
        for table_index, table in enumerate(getattr(document, "tables", []) or [])
        for result in extract_indicators_from_table(table, table_index, registry)
    ]


def find_unmatched_indicators_in_table(
    table: object, table_index: int, registry: IndicatorRegistry
) -> list[UnmatchedIndicator]:
    """Find likely OCR-corrupted indicator labels without assigning a canonical code."""

    grid = table_to_grid(table)
    if not grid:
        return []
    page_no = next((prov.page_no for prov in getattr(table, "prov", []) or []), 0)
    definitions = {definition.code: definition for definition in registry.definitions}
    unmatched: dict[tuple[str, int, int], UnmatchedIndicator] = {}
    has_module_context = any(normalize_module(cell) for row in grid for cell in row)
    if not has_module_context:
        return []

    for row_idx, row in enumerate(grid):
        for col_idx, raw_label in enumerate(row):
            if not raw_label or registry.match(raw_label) is not None:
                continue
            suggestions = registry.suggest(raw_label)
            if not suggestions:
                continue
            surrounding = row + [candidate_row[col_idx] for candidate_row in grid]
            raw_unit = next(
                (
                    cell
                    for suggestion in suggestions
                    for cell in surrounding
                    if units_compatible(cell, definitions[suggestion.code].unit)
                ),
                None,
            )
            if raw_unit is None and suggestions[0].score < 0.86:
                continue
            key = (normalize_text(raw_label).casefold(), page_no, table_index)
            unmatched[key] = UnmatchedIndicator(
                raw_label=raw_label,
                raw_unit=raw_unit,
                page_no=page_no,
                table_index=table_index,
                source="table",
                candidates=suggestions,
            )
    return list(unmatched.values())


def find_unmatched_indicators_in_document(
    document: object, registry: IndicatorRegistry
) -> list[UnmatchedIndicator]:
    """Collect likely unmatched labels from all Docling tables."""

    return [
        item
        for table_index, table in enumerate(getattr(document, "tables", []) or [])
        for item in find_unmatched_indicators_in_table(table, table_index, registry)
    ]
