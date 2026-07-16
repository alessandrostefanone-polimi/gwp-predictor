"""Targeted OCR for EPD tables whose labels and product values are page images."""

import re
from importlib.resources import files
from pathlib import Path

from .indicators import IndicatorRegistry
from .models import IndicatorResult, ModuleValue
from .normalization import parse_epd_value, units_compatible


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


def _product_labels(
    points: list[tuple[float, float, str]], columns: list[float]
) -> list[str]:
    labels: list[str] = []
    for index, column in enumerate(columns):
        parts = [
            (y, text)
            for x, y, text in points
            if y < 380
            and abs(x - column) <= 58
            and not _is_number(text)
            and text.casefold() not in {"cem", "epd", "r"}
        ]
        value = " ".join(dict.fromkeys(text for _, text in sorted(parts)))
        labels.append(value or f"Product column {index + 1}")
    return labels


def _ocr_engine():
    from rapidocr import RapidOCR
    from rapidocr.utils.typings import EngineType

    model_root = Path(str(files("rapidocr").joinpath("models")))
    params = {
        "Det.engine_type": EngineType.TORCH,
        "Cls.engine_type": EngineType.TORCH,
        "Rec.engine_type": EngineType.TORCH,
        "Det.model_path": str(model_root / "ch_PP-OCRv4_det_mobile.pth"),
        "Cls.model_path": str(model_root / "ch_ptocr_mobile_v2.0_cls_mobile.pth"),
        "Rec.model_path": str(model_root / "ch_PP-OCRv4_rec_mobile.pth"),
        "Rec.rec_keys_path": str(model_root / "ppocr_keys_v1.txt"),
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


def extract_split_table_ocr(
    pdf_path: Path, registry: IndicatorRegistry
) -> tuple[list[IndicatorResult], list[str]]:
    """Read indicator rows and product columns directly from image-heavy result pages."""

    try:
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(pdf_path)
        pages = _candidate_pages(pdf)
        if not pages:
            return [], ["Targeted OCR found no numeric result-page candidates."]
        engine = _ocr_engine()
    except Exception as exc:
        return [], [f"Targeted OCR could not initialize: {exc}"]

    results: list[IndicatorResult] = []
    canonical_products: list[str] | None = None
    for page_index in pages:
        output = engine(pdf[page_index].render(scale=2).to_numpy())
        if output.boxes is None or output.txts is None:
            continue
        points = [
            (*_center(box), text.strip())
            for box, text in zip(output.boxes, output.txts)
            if text.strip()
        ]
        columns = _cluster_columns(points)
        if not columns:
            continue
        products = _product_labels(points, columns)
        if canonical_products is None:
            canonical_products = products
        elif len(canonical_products) == len(products):
            products = canonical_products
        for label_x, label_y, raw_label in points:
            if label_x >= 190:
                continue
            definition = registry.match(raw_label)
            if definition is None:
                continue
            units = [
                text
                for x, y, text in points
                if 180 <= x < 270 and abs(y - label_y) <= 22 and not _is_number(text)
            ]
            raw_unit = " ".join(units) or None
            if raw_unit and not units_compatible(raw_unit, definition.unit):
                raw_unit = None
            values: list[ModuleValue] = []
            for column, product in zip(columns, products):
                candidate = min(
                    (
                        (abs(x - column) + 2 * abs(y - label_y), text)
                        for x, y, text in points
                        if _is_number(text)
                        and abs(x - column) <= 35
                        and abs(y - label_y) <= 18
                    ),
                    default=None,
                )
                if candidate is None:
                    continue
                parsed = parse_epd_value(candidate[1])
                values.append(
                    ModuleValue(
                        module="A1-A3",
                        product=product,
                        value=parsed.value,
                        status=parsed.status,
                        raw_value=parsed.raw,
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
    warning = (
        f"Targeted OCR inspected {len(pages)} numeric result pages and extracted "
        f"{len(results)} indicator rows."
    )
    pdf.close()
    return results, [warning]
