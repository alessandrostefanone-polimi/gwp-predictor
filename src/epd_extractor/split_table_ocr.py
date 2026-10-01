"""Targeted OCR for EPD tables whose labels and product values are page images."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from .indicators import IndicatorRegistry, detect_profile
from .models import (
    AxisSlot,
    IndicatorResult,
    LayoutCell,
    ModuleValue,
    TableLayout,
    UnmatchedIndicator,
)
from .normalization import parse_epd_value, units_compatible
from .ocr_evidence import (
    needs_numeric_verification,
    read_rotated_headers,
    verify_numeric_cell,
)
from .product_context import complete_product_label


@dataclass
class SplitTableOcrOutcome:
    """Results and diagnostics produced from PDF pixels only."""

    results: list[IndicatorResult]
    unmatched_indicators: list[UnmatchedIndicator]
    warnings: list[str]
    layouts: list[TableLayout] = field(default_factory=list)
    resolved_profile: str | None = None
    profile_text: str = ""


def _is_number(value: str) -> bool:
    return bool(re.fullmatch(r"[-+]?\d[\d.,]*(?:[eE][-+]?\d+)?", value.strip()))


def _center(box: object) -> tuple[float, float]:
    return (
        sum(float(point[0]) for point in box) / 4,
        sum(float(point[1]) for point in box) / 4,
    )


def _cluster_columns(points: list[tuple[float, float, str]]) -> list[float]:
    clusters: list[list[float]] = []
    for x in sorted(x for x, _, text in points if x >= 270 and _is_number(text)):
        cluster = next((item for item in clusters if abs(sum(item) / len(item) - x) <= 25), None)
        if cluster is None:
            clusters.append([x])
        else:
            cluster.append(x)
    return [sum(cluster) / len(cluster) for cluster in clusters if len(cluster) >= 3]


def _product_labels(points: list[tuple[float, float, str]], columns: list[float]) -> list[str]:
    numeric_rows = [
        y
        for x, y, text in points
        if _is_number(text) and any(abs(x - column) <= 35 for column in columns)
    ]
    first_numeric_row = min(numeric_rows) if numeric_rows else 400
    header_top = max(0, first_numeric_row - 260)
    header_bottom = first_numeric_row - 20
    labels: list[str] = []
    for index, column in enumerate(columns):
        parts = [
            (y, text)
            for x, y, text in points
            if header_top <= y < header_bottom
            and abs(x - column) <= 58
            and not _is_number(text)
            and text.casefold() not in {"cem", "epd", "r"}
        ]
        value = " ".join(dict.fromkeys(text for _, text in sorted(parts)))
        labels.append(value or f"Product column {index + 1}")
    return labels


def _ocr_layout(output: object, columns: list[float], page_no: int) -> TableLayout:
    """Persist original OCR boxes in PDF points (render scale 2, top-left origin)."""
    identity = f"page{page_no}:ocr0"
    points = [
        (*_center(box), text.strip())
        for box, text in zip(output.boxes, output.txts)
        if text.strip()
    ]
    first_numeric = min(
        (y for x, y, text in points if _is_number(text) and any(abs(x - c) <= 35 for c in columns)),
        default=400,
    )
    rows = sorted({y for _, y, _ in points if y >= first_numeric})
    cells = []
    for index, (box, raw_text) in enumerate(zip(output.boxes, output.txts)):
        if not raw_text.strip():
            continue
        x, y = _center(box)
        header = y < first_numeric - 20
        col = (
            0
            if x < 190
            else 1
            if x < 270
            else 2 + min(range(len(columns)), key=lambda i: abs(x - columns[i]))
        )
        row = 0 if y < first_numeric else 1 + rows.index(y)
        cells.append(
            LayoutCell(
                cell_id=f"{identity}:cell{index}",
                page_no=page_no,
                table_id=identity,
                row_start=row,
                row_end=row + 1,
                col_start=col,
                col_end=col + 1,
                text=raw_text.strip(),
                column_header=header,
                source="ocr",
                bbox={
                    "l": min(float(p[0]) for p in box) / 2,
                    "r": max(float(p[0]) for p in box) / 2,
                    "t": min(float(p[1]) for p in box) / 2,
                    "b": max(float(p[1]) for p in box) / 2,
                },
                coord_origin="TOPLEFT",
            )
        )
    return TableLayout(
        table_id=identity,
        page_no=page_no,
        cells=cells,
        slots=[
            AxisSlot(
                slot_id=f"{identity}:column{i + 2}",
                table_id=identity,
                axis="column",
                index=i + 2,
                header_cell_ids=[
                    c.cell_id for c in cells if c.column_header and c.col_start == i + 2
                ],
            )
            for i in range(len(columns))
        ],
    )


def _ocr_engine():
    from rapidocr import EngineType, RapidOCR

    # Match Docling's ONNX backend and let RapidOCR resolve/cache compatible models.
    # Hardcoded Torch paths require weights that a normal RapidOCR install lacks.
    params = {
        "Det.engine_type": EngineType.ONNXRUNTIME,
        "Cls.engine_type": EngineType.ONNXRUNTIME,
        "Rec.engine_type": EngineType.ONNXRUNTIME,
        "Global.log_level": "warning",
    }
    return RapidOCR(params=params)


def _candidate_pages(pdf: object) -> list[int]:
    candidates: list[int] = []
    halfway = max(1, len(pdf) // 2)
    for page_index in range(halfway, len(pdf)):
        text = pdf[page_index].get_textpage().get_text_range()
        if len(re.findall(r"\d+[.,]\d+", text)) >= 10:
            candidates.append(page_index)
    return candidates


def extract_split_table_ocr_detailed(
    pdf_path: Path,
    registry: IndicatorRegistry,
    *,
    auto_profile: bool = False,
    profile_text: str = "",
) -> SplitTableOcrOutcome:
    """Read indicator rows and product columns directly from image-heavy result pages."""

    pdf = None
    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(pdf_path)
        pages = _candidate_pages(pdf)
        if not pages:
            pdf.close()
            return SplitTableOcrOutcome(
                results=[],
                unmatched_indicators=[],
                warnings=["Targeted OCR found no numeric result-page candidates."],
            )
        engine = _ocr_engine()
    except Exception as exc:
        if pdf is not None:
            pdf.close()
        return SplitTableOcrOutcome(
            results=[],
            unmatched_indicators=[],
            warnings=[f"Targeted OCR could not initialize: {exc}"],
        )

    # Recognize pixels before choosing the profile-specific indicator vocabulary.
    try:
        ocr_pages = []
        for page_index in pages:
            page = pdf[page_index]
            bitmap = page.render(scale=2)
            pixels = bitmap.to_numpy()
            if pixels is not None:
                pixels = pixels.copy()
            if hasattr(bitmap, "close"):
                bitmap.close()
            output = engine(pixels, use_det=True, use_cls=True, use_rec=True)
            if output.boxes is not None and output.txts is not None:
                ocr_pages.append((page_index, page, pixels, output))
        ocr_text = "\n".join(text for _, _, _, output in ocr_pages for text in output.txts)
        resolved_profile = registry.profile
        warnings = []
        if auto_profile:
            resolved_profile, warnings = detect_profile(profile_text + "\n" + ocr_text)
            if resolved_profile:
                registry = IndicatorRegistry(resolved_profile)
        results: list[IndicatorResult] = []
        unmatched: dict[tuple[str, int], UnmatchedIndicator] = {}
        layouts: list[TableLayout] = []
        definitions = {definition.code: definition for definition in registry.definitions}
        for page_index, page, pixels, output in ocr_pages:
            indexes = [i for i, text in enumerate(output.txts) if text.strip()]
            points = [(*_center(output.boxes[i]), output.txts[i].strip()) for i in indexes]
            columns = _cluster_columns(points)
            if not columns:
                continue
            layout = _ocr_layout(output, columns, page_index + 1)
            layouts.append(layout)
            products = _product_labels(points, columns)
            row_positions = [
                y
                for x, y, label in points
                if x < 190
                and registry.match(label)
                and sum(_is_number(t) and abs(ny - y) <= 18 for nx, ny, t in points if nx >= 270)
                >= 2
            ]
            if row_positions:
                headers = read_rotated_headers(engine, pixels, columns, min(row_positions))
                for i, label in enumerate(headers):
                    if label:
                        products[i] = label
                        identity = f"{layout.table_id}:recovered-header{i}"
                        layout.cells.append(
                            LayoutCell(
                                cell_id=identity,
                                page_no=page_index + 1,
                                table_id=layout.table_id,
                                row_start=0,
                                row_end=1,
                                col_start=i + 2,
                                col_end=i + 3,
                                text=label,
                                column_header=True,
                                source="ocr",
                            )
                        )
                        layout.slots[i].header_cell_ids.append(identity)
            products = [
                label if complete_product_label(label) else f"Product column {i + 1}"
                for i, label in enumerate(products)
            ]
            for label_x, label_y, raw_label in points:
                if label_x >= 190:
                    continue
                units = [
                    text
                    for x, y, text in points
                    if 180 <= x < 270 and abs(y - label_y) <= 22 and not _is_number(text)
                ]
                raw_unit = " ".join(units) or None
                definition = registry.match(raw_label)
                if definition is None:
                    row_has_values = any(
                        _is_number(text)
                        and any(abs(x - c) <= 35 for c in columns)
                        and abs(y - label_y) <= 18
                        for x, y, text in points
                    )
                    suggestions = registry.suggest(raw_label)
                    unit_support = bool(
                        raw_unit
                        and any(
                            units_compatible(raw_unit, definitions[item.code].unit)
                            for item in suggestions
                        )
                    )
                    if (
                        row_has_values
                        and suggestions
                        and (unit_support or suggestions[0].score >= 0.86)
                    ):
                        unmatched[(raw_label.casefold(), page_index + 1)] = UnmatchedIndicator(
                            raw_label=raw_label,
                            raw_unit=raw_unit,
                            page_no=page_index + 1,
                            source="split_table_ocr",
                            candidates=suggestions,
                        )
                    continue
                if raw_unit and not units_compatible(raw_unit, definition.unit):
                    raw_unit = None
                values = []
                for column_index, (column, product) in enumerate(zip(columns, products)):
                    candidate = min(
                        (
                            (abs(x - column) + 2 * abs(y - label_y), text, point_index)
                            for point_index, (x, y, text) in enumerate(points)
                            if _is_number(text) and abs(x - column) <= 35 and abs(y - label_y) <= 18
                        ),
                        default=None,
                    )
                    if candidate is None:
                        continue
                    raw = candidate[1]
                    original_index = indexes[candidate[2]]
                    scores = getattr(output, "scores", None)
                    confidence = float(scores[original_index]) if scores is not None else None
                    verification = None
                    parsed = parse_epd_value(raw)
                    if pixels is not None and needs_numeric_verification(raw, confidence):
                        verification = verify_numeric_cell(
                            engine, page, output.boxes[original_index], raw, confidence
                        )
                        parsed = parse_epd_value(verification.selected_text or "")
                    values.append(
                        ModuleValue(
                            module="A1-A3",
                            product=product,
                            slot_id=layout.slots[column_index].slot_id,
                            source_cell_ids=[f"{layout.table_id}:cell{original_index}"],
                            value=parsed.value,
                            status=parsed.status,
                            raw_value=raw,
                            ocr_verification=verification,
                        )
                    )
                if values:
                    results.append(
                        IndicatorResult(
                            indicator=definition,
                            raw_label=raw_label,
                            raw_unit=raw_unit,
                            values=values,
                            page_no=page_index + 1,
                            orientation="split_table_ocr",
                            source="table",
                            confidence=min(0.94, 0.74 + len(values) * 0.025),
                        )
                    )
        warnings.append(
            f"Targeted OCR inspected {len(pages)} numeric result pages and extracted {len(results)} indicator rows."
        )
        return SplitTableOcrOutcome(
            results=results,
            unmatched_indicators=list(unmatched.values()),
            warnings=warnings,
            layouts=layouts,
            resolved_profile=resolved_profile,
            profile_text=ocr_text,
        )
    finally:
        pdf.close()


def extract_split_table_ocr(
    pdf_path: Path, registry: IndicatorRegistry
) -> tuple[list[IndicatorResult], list[str]]:
    """Compatibility wrapper returning the original two-item result."""

    outcome = extract_split_table_ocr_detailed(pdf_path, registry)
    return outcome.results, outcome.warnings
