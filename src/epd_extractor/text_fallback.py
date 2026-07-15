"""Conservative page-text fallback for tables not retained by Docling."""

import re

from .indicators import IndicatorRegistry
from .models import IndicatorResult, ModuleValue
from .normalization import normalize_module, normalize_text, parse_epd_value, units_compatible

PARAMETER_MARKERS = {"parameter", "parametro", "indicator", "indicatore"}
UNIT_MARKERS = {"unit", "unità", "unita", "u.m.", "u.m"}


def markdown_text_lines(text: str) -> list[str]:
    """Return non-table Markdown lines in Docling reading order."""

    lines: list[str] = []
    for raw_line in text.splitlines():
        line = normalize_text(raw_line)
        if not line or line.startswith("<!--") or line.startswith("|"):
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^[-*+]\s+", "", line).strip("`*_ ")
        if line:
            lines.append(line)
    return lines


def _targets(lines: list[str], registry: IndicatorRegistry) -> list[tuple[int, int, object, str]]:
    targets = []
    for index, line in enumerate(lines):
        definition = registry.match(line)
        if definition:
            targets.append((index, index, definition, line))
            continue
        if index + 1 < len(lines):
            joined = f"{line} {lines[index + 1]}"
            definition = registry.match(joined)
            if definition:
                targets.append((index, index + 1, definition, joined))
    return targets


def extract_indicators_from_page_text(
    page_no: int, text: str, registry: IndicatorRegistry
) -> list[IndicatorResult]:
    """Extract vertical Parameter/Unit/module blocks from flattened page text."""

    lines = markdown_text_lines(text)
    results: list[IndicatorResult] = []
    for target_start, target_end, definition, raw_label in _targets(lines, registry):
        parameter_pos = next(
            (
                index
                for index in range(target_start - 1, -1, -1)
                if lines[index].casefold() in PARAMETER_MARKERS
            ),
            None,
        )
        if parameter_pos is None:
            continue
        block_end = next(
            (
                index
                for index in range(target_end + 1, len(lines))
                if lines[index].casefold() in PARAMETER_MARKERS
            ),
            len(lines),
        )
        unit_pos = next(
            (
                index
                for index in range(target_end + 1, block_end)
                if lines[index].casefold() in UNIT_MARKERS
            ),
            None,
        )
        if unit_pos is None:
            continue

        indicator_lines = lines[parameter_pos + 1 : unit_pos]
        target_offset = next(
            (
                index
                for index, indicator in enumerate(indicator_lines)
                if registry.match(indicator)
                and registry.match(indicator).code == definition.code
            ),
            None,
        )
        if target_offset is None:
            continue
        first_module_pos = next(
            (
                index
                for index in range(unit_pos + 1, block_end)
                if normalize_module(lines[index])
            ),
            None,
        )
        if first_module_pos is None:
            continue
        unit_lines = lines[unit_pos + 1 : first_module_pos]
        raw_unit = unit_lines[target_offset] if target_offset < len(unit_lines) else None
        if raw_unit is not None and not units_compatible(raw_unit, definition.unit):
            raw_unit = None

        groups: list[list[ModuleValue]] = [[]]
        cursor = first_module_pos
        parameter_count = len(indicator_lines)
        seen_modules: set[str] = set()
        while cursor < block_end:
            module = normalize_module(lines[cursor])
            if module is None:
                break
            raw_values = lines[cursor + 1 : cursor + 1 + parameter_count]
            if len(raw_values) < parameter_count:
                break
            if module in seen_modules:
                groups.append([])
                seen_modules = set()
            parsed = parse_epd_value(raw_values[target_offset])
            groups[-1].append(
                ModuleValue(
                    module=module,
                    group=f"fallback_group_{len(groups)}" if len(groups) > 1 else None,
                    value=parsed.value,
                    status=parsed.status,
                    raw_value=parsed.raw,
                )
            )
            seen_modules.add(module)
            cursor += parameter_count + 1

        for values in groups:
            if not values:
                continue
            results.append(
                IndicatorResult(
                    indicator=definition,
                    raw_label=raw_label,
                    raw_unit=raw_unit,
                    values=values,
                    page_no=page_no,
                    table_index=None,
                    orientation="page_text",
                    source="page_text",
                    confidence=min(0.79, 0.45 + len(values) * 0.025 + (0.1 if raw_unit else 0)),
                )
            )
    return results

