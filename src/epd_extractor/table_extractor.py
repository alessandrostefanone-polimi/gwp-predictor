"""Orientation-independent extraction from Docling table cells."""

import re
from collections.abc import Iterable

from .indicators import IndicatorRegistry
from .layout import slot_id, source_cell_ids
from .models import (
    IndicatorDefinition,
    IndicatorResult,
    ModuleValue,
    TableLayout,
    TableSchema,
    UnmatchedIndicator,
)
from .normalization import (
    EpdUnitMatch,
    extract_epd_value_tokens,
    extract_module_tokens,
    match_epd_unit,
    normalize_module,
    normalize_text,
    parse_epd_value,
    units_compatible,
)
from .product_context import classify_context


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


def _find_row_unit(row: list[str], definition: IndicatorDefinition) -> EpdUnitMatch | None:
    return next(
        (match for cell in row if (match := match_epd_unit(cell, definition.unit))),
        None,
    )


def _confidence(value_count: int, has_unit: bool) -> float:
    return min(0.99, 0.60 + (0.18 if has_unit else 0) + min(value_count, 10) * 0.02)


def _row_module_columns(
    table: object,
    grid: list[list[str]],
    row_idx: int,
) -> list[tuple[str, str | None]]:
    """Return module/group pairs in physical column order for one row."""

    columns: list[tuple[str, str | None]] = []
    for col_idx in range(len(grid[row_idx])):
        module, group = _module_and_group(_header_parts(table, grid, row_idx, col_idx))
        if module is not None:
            columns.append((module, group))
    return columns


def _header_module_columns(
    table: object,
    grid: list[list[str]],
    row_idx: int,
) -> list[tuple[str, None]]:
    """Recover modules from merged header cells in physical reading order."""

    cells = getattr(getattr(table, "data", None), "table_cells", []) or []
    headers = sorted(
        (
            cell
            for cell in cells
            if getattr(cell, "column_header", False) and cell.start_row_offset_idx < row_idx
        ),
        key=lambda cell: (cell.start_row_offset_idx, cell.start_col_offset_idx),
    )
    modules = [module for cell in headers for module in extract_module_tokens(cell.text)]
    if not modules:
        modules = [
            module
            for header_row in grid[:row_idx]
            for cell in header_row
            for module in extract_module_tokens(cell)
        ]
    return [(module, None) for module in modules]


def _remove_indicator_prefix(text: str, definition: IndicatorDefinition) -> str:
    """Remove a leading indicator code while retaining merged unit/value content."""

    code_pattern = re.escape(definition.code).replace(r"\-", r"[\s-]*")
    return normalize_text(re.sub(rf"^\s*{code_pattern}\b", "", text, count=1, flags=re.I))


def _ordered_row_tokens(
    row: list[str],
    label_col: int,
    definition: IndicatorDefinition,
) -> list[str]:
    """Collect EPD values in reading order after removing labels and unit fragments."""

    tokens: list[str] = []
    for col_idx, cell in enumerate(row):
        residual = _remove_indicator_prefix(cell, definition) if col_idx == label_col else cell
        if unit_match := match_epd_unit(residual, definition.unit):
            residual = unit_match.residual
        tokens.extend(extract_epd_value_tokens(residual))
    return tokens


def _repair_row_alignment(
    table: object,
    grid: list[list[str]],
    row_idx: int,
    label_col: int,
    definition: IndicatorDefinition,
    positional_values: list[ModuleValue],
    unit_match: EpdUnitMatch | None,
) -> list[ModuleValue] | None:
    """Repair a row only when value order and module cardinality are unambiguous."""

    raw_values = _ordered_row_tokens(grid[row_idx], label_col, definition)
    physical_columns = _row_module_columns(table, grid, row_idx)
    header_columns = _header_module_columns(table, grid, row_idx)
    module_columns = next(
        (
            columns
            for columns in (physical_columns, header_columns)
            if len(columns) == len(raw_values)
            and len(columns) >= 2
            and len({module for module, _ in columns}) == len(columns)
        ),
        None,
    )
    if module_columns is None:
        return None

    modules = [module for module, _ in module_columns]
    covered_modules = {value.module for value in positional_values}
    has_merged_values = any(len(extract_epd_value_tokens(cell)) > 1 for cell in grid[row_idx])
    suspicious = (
        covered_modules != set(modules)
        or len(positional_values) != len(module_columns)
        or has_merged_values
        or bool(unit_match and unit_match.embedded_values)
    )
    if not suspicious:
        return None

    repaired: list[ModuleValue] = []
    for (module, group), raw_value in zip(module_columns, raw_values, strict=True):
        parsed = parse_epd_value(raw_value)
        repaired.append(
            ModuleValue(
                module=module,
                group=group,
                product=group if _looks_like_product_label(group) else None,
                value=parsed.value,
                status=parsed.status,
                raw_value=parsed.raw,
            )
        )
    return repaired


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
    unit_match = _find_row_unit(row, definition)
    raw_unit = unit_match.raw_unit if unit_match else None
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
                slot_id=slot_id(page_no, table_index, "column", col_idx),
                source_cell_ids=source_cell_ids(table, table_index, row_idx, col_idx),
                group=group,
                product=group if _looks_like_product_label(group) else None,
                value=parsed.value,
                status=parsed.status,
                raw_value=parsed.raw,
            )
        )
    repaired_values = _repair_row_alignment(
        table,
        grid,
        row_idx,
        label_col,
        definition,
        values,
        unit_match,
    )
    alignment_repaired = repaired_values is not None
    if repaired_values is not None:
        for value in repaired_values:
            value.source_cell_ids = source_cell_ids(table, table_index, row_idx)
            columns = [
                col
                for col in range(len(row))
                if _module_and_group(_header_parts(table, grid, row_idx, col))[0] == value.module
            ]
            if len(columns) == 1:
                value.slot_id = slot_id(page_no, table_index, "column", columns[0])
        values = repaired_values
    elif any(len(extract_epd_value_tokens(cell)) > 1 for cell in row) or bool(
        unit_match and unit_match.embedded_values
    ):
        # The physical cells are known to be merged, but header/value cardinality
        # could not establish a unique reconstruction. Dropping the row produces a
        # visible missing extraction instead of shifted numeric mismatches.
        return None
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
        confidence=max(
            0.0,
            _confidence(len(values), raw_unit is not None) - (0.08 if alignment_repaired else 0),
        ),
        alignment_repaired=alignment_repaired,
    )


def _is_scenario_heading(text: str) -> bool:
    lowered = normalize_text(text).casefold()
    return bool(
        re.search(r"\bscenario\b|\bszenario\b", lowered)
        or any(token in lowered for token in ("landfill", "recycling", "re-use", "reuse"))
    )


def _looks_like_product_label(text: str | None) -> bool:
    """Recognize explicit product/variant headers without treating groups as products."""

    return classify_context(text) == "product"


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
    table: object,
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
            match.raw_unit
            for row_idx in range(header_row + 1, first_module_row)
            if (match := match_epd_unit(grid[row_idx][indicator_col], definition.unit))
            and not match.embedded_values
        ),
        None,
    )
    if (
        raw_unit is None
        and (label_unit := match_epd_unit(raw_label, definition.unit))
        and not label_unit.embedded_values
    ):
        raw_unit = label_unit.raw_unit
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
                slot_id=slot_id(page_no, table_index, "row", row_idx),
                source_cell_ids=source_cell_ids(table, table_index, row_idx, indicator_col),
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
    table: object, table_index: int, registry: IndicatorRegistry,
    resolved_schema: TableSchema | None = None,
) -> list[IndicatorResult]:
    """Extract every catalog indicator from one table in either orientation."""

    if resolved_schema is not None:
        return _extract_with_schema(table, table_index, registry, resolved_schema)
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
                table, grid, table_index, page_no, row_idx, col_idx, raw_label, definition
            )
            candidates = [item for item in (row_result, column_result) if item is not None]
            if candidates:
                results.append(
                    max(candidates, key=lambda item: (len(item.values), item.confidence))
                )
    deduplicated: dict[tuple, IndicatorResult] = {}
    for result in results:
        deduplicated[_result_key(result)] = result
    return list(deduplicated.values())


def _extract_with_schema(
    table: object, table_index: int, registry: IndicatorRegistry, schema: TableSchema
) -> list[IndicatorResult]:
    from .layout import build_table_layout

    layout = build_table_layout(table, table_index)
    results = extract_indicators_from_layout(layout, table_index, registry, schema)
    if schema.header_source_table_id is None:
        # Keep the existing parser's treatment of explicit-table unit aliases and
        # footnotes. Require complete, identical module order; never reintroduce
        # the shifted partial rows that geometry reconstruction rejected.
        represented = {(r.indicator.code, r.raw_label) for r in results}
        for original in extract_indicators_from_table(table, table_index, registry):
            if (original.indicator.code, original.raw_label) in represented:
                continue
            if [v.module for v in original.values] != [c.module for c in schema.columns]:
                continue
            original.product = schema.product or original.product
            results.append(original)
    return results


def extract_indicators_from_layout(
    layout: TableLayout, table_index: int, registry: IndicatorRegistry, schema: TableSchema
) -> list[IndicatorResult]:
    """Interpret a physical layout without manufacturing a Docling table object."""
    from .table_continuation import physical_rows, value_row

    results = []
    for row in physical_rows(layout):
        found = value_row(row, registry)
        if found is None:
            continue
        definition, cells, parts, raw_unit = found
        tokens = [(cell, token) for cell, group in zip(cells, parts) for token in group]
        if len(tokens) != len(schema.columns):
            # Do not emit a shifted subset when a fragment has missing/merged values.
            continue
        values = []
        for column, (cell, token) in zip(schema.columns, tokens):
            parsed = parse_epd_value(token)
            values.append(ModuleValue(
                module=column.module, group=column.group, product=column.product,
                slot_id=slot_id(layout.page_no, table_index, "column", cell.col_start),
                source_cell_ids=[cell.cell_id],
                inherited_header_cell_ids=(
                    column.header_cell_ids if schema.header_source_table_id else []
                ),
                value=parsed.value, status=parsed.status, raw_value=parsed.raw,
            ))
        results.append(IndicatorResult(
            indicator=definition, raw_label=row[0].text, raw_unit=raw_unit,
            product=schema.product, values=values, page_no=layout.page_no,
            table_index=table_index, orientation="row",
            source="native_pdf_text" if row[0].source == "native_pdf_text" else "table",
            confidence=_confidence(len(values), True) - (0.08 if schema.header_source_table_id else 0),
            alignment_repaired=True,
        ))
    return results


def extract_indicators_from_document(
    document: object, registry: IndicatorRegistry,
    schemas: dict[str, TableSchema] | None = None,
) -> list[IndicatorResult]:
    """Extract catalog indicators from all structured document tables."""

    return [
        result
        for table_index, table in enumerate(getattr(document, "tables", []) or [])
        for result in extract_indicators_from_table(
            table, table_index, registry,
            (schemas or {}).get(
                f"page{next((p.page_no for p in getattr(table, 'prov', []) or []), 0)}:table{table_index}"
            ),
        )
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
