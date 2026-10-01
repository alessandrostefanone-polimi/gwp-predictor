"""Document-pixel evidence for rotated identities and suspicious numeric readings."""

import re

import numpy as np

from .models import OcrReading, OcrVerification
from .normalization import normalize_text, parse_epd_value
from .product_context import complete_product_label


def _header_label(texts: list[str]) -> str | None:
    # OCR reading order is unstable for stacked, rotated header lines.
    texts = [normalize_text(t).replace("\u0160uper", "Super") for t in texts]
    families = [t for t in texts if re.search(r"\bCEM", t, re.I)]
    grades = [t for t in texts if re.fullmatch(r"\d+[.,]\d+\s*[RN](?:\s+SR)?", t, re.I)]
    suffixes = [t for t in texts if re.fullmatch(r"(?:SR|Super[A-Z])", t, re.I)]
    if families:
        text = " ".join(families + grades + suffixes)
        cement = re.search(
            r"\bCEM\s*[IVX]+(?:\s*/?\s*[A-Z])?(?:\s*-\s*[A-Z]+)?"
            r"(?:\s*\([A-Z \-]+\))?\s*\d+[.,]\d+\s*[RN](?:\s+SR)?(?:\s+Super[A-Z])?",
            text,
            re.I,
        )
        return cement.group().strip() if cement else None
    # Generic identities require a complete word; isolated fragments from page
    # titles and upside-down alphanumeric noise are not product evidence.
    pieces = [
        t
        for t in texts
        if re.fullmatch(r"[A-Za-z]{4,}(?: [A-Za-z]{3,})*", t) and complete_product_label(t)
    ]
    label = " ".join(sorted({word for piece in pieces for word in piece.split()}, key=str.casefold))
    return label if label and len(label) <= 90 else None


def read_rotated_headers(engine, pixels, columns: list[float], first_row: float):
    """Read each physical header independently; no column-count-based propagation."""
    if pixels is None or len(columns) < 2:
        return [None] * len(columns)
    distance = min(b - a for a, b in zip(columns, columns[1:]))
    labels = []
    for index, center in enumerate(columns):
        left = (columns[index - 1] + center) / 2 if index else center - distance / 2
        right = (
            (center + columns[index + 1]) / 2 if index + 1 < len(columns) else center + distance / 2
        )
        crop = pixels[
            max(0, int(first_row - 380)) : max(0, int(first_row - 18)),
            max(0, int(left)) : min(pixels.shape[1], int(right)),
        ]
        candidates = []
        if crop.size:
            for rotation in (1, 3):
                output = engine(
                    np.rot90(crop, rotation).copy(), use_det=True, use_cls=True, use_rec=True
                )
                texts = list(output.txts) if output.txts is not None else []
                scores = getattr(output, "scores", None)
                if scores is not None:
                    texts = [t for t, score in zip(texts, scores) if score >= 0.90]
                label = _header_label(texts)
                if label:
                    candidates.append(label)
        # Both orientations must not yield conflicting plausible identities.
        unique = {re.sub(r"\W", "", label).casefold(): label for label in candidates}
        labels.append(next(iter(unique.values())) if len(unique) == 1 else None)
    return labels


def needs_numeric_verification(raw: str, confidence: float | None) -> bool:
    return bool(re.fullmatch(r"[-+]?0\d*[1-9]\d*", raw.strip())) or (
        confidence is not None and confidence < 0.90
    )


def resolve_numeric_readings(
    raw: str, confidence: float | None, readings: list[OcrReading]
) -> OcrVerification:
    reliable = [r for r in readings if r.confidence is not None and r.confidence >= 0.90]
    parsed = [parse_epd_value(r.text) for r in reliable]
    agree = (
        len(reliable) >= 2
        and len({r.render_scale for r in reliable}) >= 2
        and all(p.status == "value" and p.value is not None for p in parsed)
        and len({p.value for p in parsed}) == 1
    )
    original = parse_epd_value(raw)
    return OcrVerification(
        original_text=raw,
        original_confidence=confidence,
        readings=readings,
        status=("verified" if parsed[0].value == original.value else "corrected")
        if agree
        else "uncertain",
        selected_text=reliable[0].text if agree else None,
        reason=(
            "Two high-confidence pixel rereads at different resolutions agree."
            if agree
            else "Pixel rereads do not establish a reliable numeric value."
        ),
    )


def verify_numeric_cell(engine, page, box, raw: str, confidence: float | None):
    readings = []
    for scale in (3, 4):
        bitmap = page.render(scale=scale)
        try:
            pixels = bitmap.to_numpy()
            left = max(0, int(min(p[0] for p in box) * scale / 2) - 3 * scale)
            right = min(pixels.shape[1], int(max(p[0] for p in box) * scale / 2) + 3 * scale)
            top = max(0, int(min(p[1] for p in box) * scale / 2) - 3 * scale)
            bottom = min(pixels.shape[0], int(max(p[1] for p in box) * scale / 2) + 3 * scale)
            crop = pixels[top:bottom, left:right].copy()
            if not crop.size:
                continue
            output = engine(crop, use_det=False, use_cls=False, use_rec=True)
            if output.txts is not None and len(output.txts) == 1:
                scores = getattr(output, "scores", None)
                readings.append(
                    OcrReading(
                        text=output.txts[0],
                        confidence=float(scores[0]) if scores is not None else None,
                        render_scale=scale,
                    )
                )
        finally:
            bitmap.close()
    return resolve_numeric_readings(raw, confidence, readings)
