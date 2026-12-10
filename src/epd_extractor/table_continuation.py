"""Resolve physical table fragments before parsing their values.

No database metadata or environmental-value agreement is used to establish links.
Original layouts are immutable; inherited headers are separate evidence.
"""

import re
from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from .indicators import IndicatorRegistry
from .models import LayoutCell, SchemaColumn, TableLayout, TableLink, TableSchema
from .normalization import (
    extract_epd_value_tokens,
    extract_module_tokens,
    match_epd_unit,
    normalize_text,
    normalized_key,
    units_compatible,
)
from .product_context import classify_context


@dataclass
class TableResolution:
    schemas: dict[str, TableSchema] = field(default_factory=dict)
    links: list[TableLink] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    native_layouts: list[TableLayout] = field(default_factory=list)


def physical_rows(layout: TableLayout) -> list[list[LayoutCell]]:
    """Read cells by physical x, even when Docling's logical columns are shifted."""
    rows: dict[int, list[LayoutCell]] = {}
    for cell in layout.cells:
        rows.setdefault(cell.row_start, []).append(cell)
    return [
        sorted(row, key=lambda c: c.bbox["l"] if c.bbox else c.col_start)
        for _, row in sorted(rows.items())
    ]


def value_row(row: list[LayoutCell], registry: IndicatorRegistry):
    """Recognize a result row, excluding acronym/definition and percentage tables."""
    if not row or any(c.bbox is None for c in row):
        return None
    label = row[0].text
    definition = registry.match(label)
    merged_unit = None
    if definition is not None:
        match = match_epd_unit(label, definition.unit)
        if match and registry.match(match.residual) == definition:
            merged_unit = match
    if definition is None:
        # Docling sometimes combines the indicator and unit into the first cell.
        for candidate in registry.definitions:
            match = match_epd_unit(label, candidate.unit)
            if match and registry.match(match.residual) == candidate:
                definition, merged_unit = candidate, match
                break
    if definition is None or len(row) < 3:
        return None
    if not merged_unit and not units_compatible(row[1].text, definition.unit):
        return None
    values = row[1:] if merged_unit else row[2:]
    tokens = [extract_epd_value_tokens(c.text) for c in values]
    if any(not t or "%" in c.text for c, t in zip(values, tokens)):
        return None
    for cell, parts in zip(values, tokens):
        residual = normalize_text(cell.text)
        for token in parts:
            residual = residual.replace(token, "", 1)
        if residual.strip(" ,;|"):
            return None
    if sum(map(len, tokens)) < 2:
        return None
    return definition, values, tokens, merged_unit.raw_unit if merged_unit else row[1].text


def _positions(values: list[LayoutCell], tokens: list[list[str]]) -> list[float]:
    return [
        cell.bbox["l"] + (i + 0.5) * (cell.bbox["r"] - cell.bbox["l"]) / len(parts)
        for cell, parts in zip(values, tokens)
        for i in range(len(parts))
    ]


def _signature(layout: TableLayout, registry: IndicatorRegistry) -> list[float]:
    positions = [
        _positions(found[1], found[2])
        for row in physical_rows(layout)
        if (found := value_row(row, registry))
    ]
    if not positions:
        return []
    counts = Counter(len(p) for p in positions)
    count, frequency = counts.most_common(1)[0]
    if frequency <= len(positions) / 2 and len(counts) > 1:
        return []
    positions = [p for p in positions if len(p) == count]
    return [median(column) for column in zip(*positions)]


def _compatible(left: list[float], right: list[float]) -> bool:
    if len(left) != len(right) or len(left) < 2:
        return False
    # Require both comparable placement and relative spacing. Column count alone
    # never establishes a continuation, including for all-zero result rows.
    span = max(left[-1] - left[0], right[-1] - right[0], 1)
    return all(abs(a - b) <= max(5, span * 0.025) for a, b in zip(left, right))


def _explicit_schema(layout: TableLayout, signature: list[float]) -> TableSchema | None:
    if any(re.search(r"\bscenario\b", c.text, re.I) for c in layout.cells):
        # The existing column/row parser handles scenario transitions. Do not
        # flatten those sections into one schema or export it to another table.
        return None
    headers = [c for c in layout.cells if c.column_header and extract_module_tokens(c.text)]
    if not headers or not signature or any(c.bbox is None for c in headers):
        return None
    last_row = max(c.row_start for c in headers)
    # A module in the same explicit header row may lack Docling's header flag.
    headers = [c for c in layout.cells if c.row_start == last_row and extract_module_tokens(c.text)]
    if any(c.bbox is None for c in headers):
        return None
    headers = sorted((c for c in headers if c.row_start == last_row), key=lambda c: c.bbox["l"])
    columns = []
    for cell in headers:
        # A product header must span the physical module position. It is not
        # inferred from the number of product columns or from numeric similarity.
        parents = [
            c
            for c in layout.cells
            if c.column_header
            and c.row_start < cell.row_start
            and c.col_start <= cell.col_start < c.col_end
            and classify_context(c.text, product_position=True) == "product"
        ]
        product = parents[-1].text if len(parents) == 1 else None
        for module in extract_module_tokens(cell.text):
            columns.append(
                SchemaColumn(
                    module=module,
                    group=product,
                    product=product,
                    x=0,
                    header_cell_ids=[cell.cell_id] + [c.cell_id for c in parents],
                )
            )
    if len(columns) != len(signature):
        return None
    if len({(c.module, c.product) for c in columns}) != len(columns):
        return None
    for column, x in zip(columns, signature):
        column.x = x
    return TableSchema(table_id=layout.table_id, columns=columns)


def _boundary_continuation(
    previous: TableLayout, current: TableLayout, page_heights: dict[int, float]
) -> bool:
    if any(c.bbox is None or c.coord_origin != "TOPLEFT" for c in previous.cells + current.cells):
        return False
    end = max(c.bbox["b"] for c in previous.cells)
    start = min(c.bbox["t"] for c in current.cells)
    if previous.page_no == current.page_no:
        return 0 <= start - end <= 72
    height = page_heights.get(previous.page_no)
    next_height = page_heights.get(current.page_no)
    return bool(height and next_height and end >= 0.7 * height and start <= 0.22 * next_height)


def resolve_table_continuations(
    layouts: list[TableLayout],
    registry: IndicatorRegistry,
    *,
    page_products: dict[int, str | None] | None = None,
    blocked_pages: set[int] | None = None,
    page_heights: dict[int, float] | None = None,
) -> TableResolution:
    """Link nearby result fragments, stopping at conflicting or ambiguous evidence."""
    plan = TableResolution()
    products = page_products or {}
    blocked = blocked_pages or set()
    heights = page_heights or {}
    prior: TableLayout | None = None
    signatures: dict[str, list[float]] = {}
    indicator_sets: dict[str, set[str]] = {}
    has_native = any(c.source == "native_pdf_text" for layout in layouts for c in layout.cells)

    def reading_order(pair):
        index, layout = pair
        top = min((c.bbox["t"] for c in layout.cells
                   if c.bbox and c.coord_origin == "TOPLEFT"), default=float("inf"))
        return (layout.page_no, top if has_native else index, index)

    for _, layout in sorted(enumerate(layouts), key=reading_order):
        signature = _signature(layout, registry)
        if not signature:
            if any(value_row(row, registry) for row in physical_rows(layout)) or any(
                c.column_header and extract_module_tokens(c.text) for c in layout.cells
            ):
                plan.diagnostics.append(
                    f"{layout.table_id}: unresolved result table interrupts continuation tracking."
                )
                prior = None
            # Legends contain no compatible numeric result rows. They neither
            # supply a schema nor break an otherwise verified product section.
            continue
        signatures[layout.table_id] = signature
        indicator_sets[layout.table_id] = {
            found[0].code for row in physical_rows(layout) if (found := value_row(row, registry))
        }
        schema = _explicit_schema(layout, signature)
        has_headers = any(c.column_header and extract_module_tokens(c.text) for c in layout.cells)
        explicit_product = products.get(layout.page_no)
        if schema:
            schema.product = explicit_product
            schema.product_source_table_id = layout.table_id if explicit_product else None
            plan.schemas[layout.table_id] = schema
        eligible = (
            prior is not None
            and 0 <= layout.page_no - prior.page_no <= 1
            and prior.table_id in plan.schemas
            and not any(p in blocked for p in range(prior.page_no, layout.page_no + 1))
            and _compatible(signatures[prior.table_id], signature)
            and not indicator_sets[prior.table_id] & indicator_sets[layout.table_id]
            and not any(re.search(r"\bscenario\b", c.text, re.I) for c in layout.cells)
        )
        if eligible:
            parent = plan.schemas[prior.table_id]
            conflict = bool(
                explicit_product
                and parent.product
                and normalized_key(explicit_product) != normalized_key(parent.product)
            )
            if not conflict and not has_headers and _boundary_continuation(prior, layout, heights):
                schema = parent.model_copy(deep=True)
                schema.table_id = layout.table_id
                schema.header_source_table_id = parent.header_source_table_id or prior.table_id
                schema.product = explicit_product or parent.product
                if explicit_product:
                    schema.product_source_table_id = layout.table_id
                for column, x in zip(schema.columns, signature):
                    column.x = x
                plan.schemas[layout.table_id] = schema
                plan.links.append(
                    TableLink(
                        link_id=f"continuation:{prior.table_id}->{layout.table_id}",
                        source_table_id=prior.table_id,
                        target_table_id=layout.table_id,
                        relationship="continues_table",
                        column_mapping={i: i for i in range(len(signature))},
                        evidence=[
                            "Adjacent result fragments with matching physical value columns.",
                            "Missing module headers; verified page/fragment boundary.",
                        ],
                    )
                )
            elif not conflict and schema and parent.product and not explicit_product:
                if [(c.module, c.product) for c in schema.columns] == [
                    (c.module, c.product) for c in parent.columns
                ] and not any(c.product for c in schema.columns):
                    schema.product = parent.product
                    schema.product_source_table_id = (
                        parent.product_source_table_id or prior.table_id
                    )
                    plan.links.append(
                        TableLink(
                            link_id=f"product-section:{prior.table_id}->{layout.table_id}",
                            source_table_id=prior.table_id,
                            target_table_id=layout.table_id,
                            relationship="same_product_section",
                            evidence=[
                                "Adjacent result tables with compatible explicit modules and geometry.",
                                "No competing product, plant, or scenario heading.",
                            ],
                        )
                    )
        if schema is None:
            plan.diagnostics.append(
                f"{layout.table_id}: result rows have no unambiguous resolved header schema; "
                "no headers or product identity inherited."
            )
        prior = layout
    return plan
