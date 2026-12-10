"""Recover orphan result rows from native PDF characters at page boundaries.

This module reads document geometry only. It has no access to benchmark records,
expected environmental values, or database identities.
"""

import re
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .indicators import IndicatorRegistry
from .models import AxisSlot, LayoutCell, TableLayout, TableSchema
from .normalization import extract_module_tokens, normalize_text, units_compatible
from .table_continuation import _compatible, physical_rows, value_row


@dataclass(frozen=True)
class NativeWord:
    text: str
    box: tuple[float, float, float, float]  # left, top, right, bottom
    char_indices: tuple[int, ...]


@dataclass
class BoundaryText:
    height: float
    words: list[NativeWord]


@dataclass
class NativeRecovery:
    layouts: list[TableLayout] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def _box(words: list[NativeWord]) -> tuple[float, float, float, float]:
    return (
        min(w.box[0] for w in words),
        min(w.box[1] for w in words),
        max(w.box[2] for w in words),
        max(w.box[3] for w in words),
    )


def read_boundary_words(path: Path, page_no: int) -> BoundaryText:
    """Retain original PDF character indices, including misclassified headers."""
    import pypdfium2 as pdfium

    with closing(pdfium.PdfDocument(path)) as pdf:
        with closing(pdf[page_no - 1]) as page:
            height = page.get_height()
            with closing(page.get_textpage()) as text:
                words: list[NativeWord] = []
                chars: list[NativeWord] = []

                def flush():
                    if chars:
                        words.append(
                            NativeWord(
                                "".join(c.text for c in chars),
                                _box(chars),
                                tuple(i for c in chars for i in c.char_indices),
                            )
                        )
                        chars.clear()

                for index in range(text.count_chars()):
                    char = text.get_text_range(index, 1)
                    left, bottom, right, top = text.get_charbox(index)
                    if not char or char.isspace() or height - top > height * 0.22:
                        flush()
                        continue
                    if right <= left or top <= bottom:
                        continue
                    box = (left, height - top, right, height - bottom)
                    if chars and (
                        left - chars[-1].box[2] > 3 or abs(box[3] - chars[-1].box[3]) > 7
                    ):
                        flush()
                    chars.append(NativeWord(char, box, (index,)))
                flush()
                return BoundaryText(height, words)


def native_lines(words: list[NativeWord]) -> list[list[NativeWord]]:
    """Group physical lines, allowing superscripts in units such as m³."""
    lines: list[list[NativeWord]] = []
    for word in sorted(words, key=lambda w: (w.box[1], w.box[0])):
        candidates = []
        for line in lines:
            bounds = _box(line)
            overlap = min(bounds[3], word.box[3]) - max(bounds[1], word.box[1])
            if overlap >= 0.3 * min(bounds[3] - bounds[1], word.box[3] - word.box[1]):
                candidates.append(line)
        if len(candidates) == 1:
            candidates[0].append(word)
        else:
            lines.append([word])
    return [
        sorted(line, key=lambda w: w.box[0])
        for line in sorted(lines, key=lambda line: _box(line)[1])
    ]


def _bounds(layout: TableLayout):
    if not layout.cells or any(c.bbox is None or c.coord_origin != "TOPLEFT" for c in layout.cells):
        return None
    return (
        min(c.bbox["l"] for c in layout.cells),
        min(c.bbox["t"] for c in layout.cells),
        max(c.bbox["r"] for c in layout.cells),
        max(c.bbox["b"] for c in layout.cells),
    )


def _anchors(layout: TableLayout, schema: TableSchema, registry: IndicatorRegistry):
    for row in physical_rows(layout):
        found = value_row(row, registry)
        if found and units_compatible(row[1].text, found[0].unit):
            return [(c.bbox["l"] + c.bbox["r"]) / 2 for c in row[:2]] + [
                column.x for column in schema.columns
            ]
    return None


def _fragment_cells(
    words: list[NativeWord],
    anchors: list[float],
    page: int,
    identity: str,
    row: int,
) -> list[LayoutCell] | None:
    edges = (
        [anchors[0] - (anchors[1] - anchors[0]) / 2]
        + [(a + b) / 2 for a, b in zip(anchors, anchors[1:])]
        + [anchors[-1] + (anchors[-1] - anchors[-2]) / 2]
    )
    groups: list[list[NativeWord]] = [[] for _ in anchors]
    for word in words:
        center = (word.box[0] + word.box[2]) / 2
        slots = [i for i in range(len(anchors)) if edges[i] <= center < edges[i + 1]]
        if len(slots) != 1:
            return None
        index = slots[0]
        if word.box[0] < edges[index] - 2 or word.box[2] > edges[index + 1] + 2:
            return None
        groups[index].append(word)
    if any(not group for group in groups):
        return None
    cells = []
    for column, group in enumerate(groups):
        group.sort(key=lambda w: min(w.char_indices))
        left, top, right, bottom = _box(group)
        cells.append(
            LayoutCell(
                cell_id=f"{identity}:native:row{row}:column{column}",
                table_id=identity,
                page_no=page,
                row_start=row,
                row_end=row + 1,
                col_start=column,
                col_end=column + 1,
                text=normalize_text(" ".join(w.text for w in group)),
                raw_text=" ".join(w.text for w in group),
                bbox={"l": left, "t": top, "r": right, "b": bottom},
                coord_origin="TOPLEFT",
                source="native_pdf_text",
                native_char_indices=sorted(i for word in group for i in word.char_indices),
            )
        )
    return cells


def recover_orphan_rows(
    path: Path,
    layouts: list[TableLayout],
    schemas: dict[str, TableSchema],
    registry: IndicatorRegistry,
    page_heights: dict[int, float],
    *,
    heading_conflicts: Callable[[str, str | None], bool],
) -> NativeRecovery:
    """Recover only complete, unambiguous rows outside already detected tables."""
    recovery = NativeRecovery()
    for page in sorted(page_heights):
        preceding = [layout for layout in layouts if layout.page_no == page - 1]
        sources = [layout for layout in preceding if layout.table_id in schemas and _bounds(layout)]
        if not sources:
            continue
        source = max(sources, key=lambda layout: _bounds(layout)[3])
        schema = schemas[source.table_id]
        if not schema.product and not all(c.product for c in schema.columns):
            continue
        if _bounds(source)[3] < page_heights[page - 1] * 0.7:
            continue
        if any(
            _bounds(other)
            and _bounds(other)[1] > _bounds(source)[3]
            and any(c.column_header and extract_module_tokens(c.text) for c in other.cells)
            for other in preceding
        ):
            continue
        anchors = _anchors(source, schema, registry)
        if not anchors or len(anchors) < 4 or any(a >= b for a, b in zip(anchors, anchors[1:])):
            continue
        try:
            boundary = read_boundary_words(path, page)
        except Exception as exc:
            recovery.diagnostics.append(f"page{page}: native boundary text unavailable: {exc}")
            continue
        lines = native_lines(boundary.words)
        identity = f"page{page}:table{len(layouts) + len(recovery.layouts)}"
        existing = [
            bounds for layout in layouts if layout.page_no == page and (bounds := _bounds(layout))
        ]
        accepted: list[LayoutCell] = []
        seen_codes = {
            found[0].code for row in physical_rows(source) if (found := value_row(row, registry))
        }
        for index, line in enumerate(lines):
            label_words = [
                w
                for w in line
                if abs((w.box[0] + w.box[2]) / 2 - anchors[0]) <= (anchors[1] - anchors[0]) * 0.45
                and registry.match(w.text)
            ]
            if len(label_words) != 1:
                continue
            label = label_words[0]
            x, y = (label.box[0] + label.box[2]) / 2, (label.box[1] + label.box[3]) / 2
            if y > boundary.height * 0.22:
                continue
            if any(
                left <= x <= right and top <= y <= bottom for left, top, right, bottom in existing
            ):
                continue
            definition = registry.match(label.text)
            reason = None
            if definition.code in seen_codes:
                reason = "indicator already present in the preceding table/fragment"
            elif any(
                heading_conflicts(" ".join(w.text for w in prior), schema.product)
                for prior in lines[:index]
            ):
                reason = "competing product, plant, or scenario heading before the row"
            row_words = list(line)
            # Wrapped exponents may continue on the next physical line. Only
            # numeric fragments in value columns can be included in this band.
            for following in lines[index + 1 :]:
                band = _box(row_words)
                if (
                    _box(following)[1] - band[3] > 7
                    or _box(following)[3] - _box(line)[1] > 26
                    or any(
                        w.box[0] < (anchors[1] + anchors[2]) / 2
                        or not re.fullmatch(r"[\dEe.,+\-]+", w.text)
                        for w in following
                    )
                ):
                    break
                row_words.extend(following)
            cells = _fragment_cells(
                row_words, anchors, page, identity, len(accepted) // len(anchors)
            )
            parsed = value_row(cells, registry) if cells else None
            if not parsed or any(len(tokens) != 1 for tokens in parsed[2]):
                reason = (
                    reason
                    or "unit or complete one-value-per-column alignment could not be verified"
                )
            elif not _compatible(
                [c.x for c in schema.columns],
                [(c.bbox["l"] + c.bbox["r"]) / 2 for c in cells[2:]],
            ):
                reason = reason or "value positions do not match the preceding table columns"
            if reason:
                recovery.diagnostics.append(
                    f"page{page} {label.text}: native boundary recovery rejected: {reason}."
                )
                continue
            accepted.extend(cells)
            seen_codes.add(definition.code)
        if accepted:
            recovery.layouts.append(
                TableLayout(
                    table_id=identity,
                    page_no=page,
                    cells=accepted,
                    slots=[
                        AxisSlot(
                            slot_id=f"{identity}:column{i}",
                            table_id=identity,
                            axis="column",
                            index=i,
                        )
                        for i in range(len(anchors))
                    ],
                )
            )
    return recovery
