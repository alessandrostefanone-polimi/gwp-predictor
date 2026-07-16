"""Text, number, module, and unit normalization helpers."""

import re
import unicodedata
from dataclasses import dataclass

from .models import ValueStatus

MODULE_RE = re.compile(
    r"^(?:A[1-5](?:\s*-\s*A?[1-5])?|B[1-7](?:\s*-\s*B?[1-7])?"
    r"|C[1-4](?:\s*-\s*C?[1-4])?|D)$",
    re.IGNORECASE,
)
MISSING_STATUSES: dict[str, ValueStatus] = {
    "mnd": "MND",
    "mnr": "MNR",
    "ina": "INA",
    "agg": "AGG",
    "nd": "missing",
    "n/a": "missing",
    "na": "missing",
    "-": "missing",
    "--": "missing",
    "": "missing",
}


def normalize_text(value: object) -> str:
    """Normalize whitespace, Unicode punctuation, and common OCR artifacts."""

    text = str(value or "").replace("\u00a0", " ")
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = text.replace("₂", "2").replace("₄", "4").replace("³", "3")
    return re.sub(r"\s+", " ", text).strip()


def normalized_key(value: object) -> str:
    """Produce a comparison key that tolerates punctuation and split OCR words."""

    text = unicodedata.normalize("NFKD", normalize_text(value)).casefold()
    return re.sub(r"[^a-z0-9]+", "", text)


def normalize_module(value: object) -> str | None:
    """Return a canonical EN 15804 lifecycle module label."""

    text = normalize_text(value).upper()
    text = re.sub(r"^(?:TOT(?:AL)?\.?|TOTALE)\s*", "", text)
    if not MODULE_RE.fullmatch(text):
        return None
    match = re.fullmatch(r"([ABC])(\d)(?:\s*-\s*[ABC]?(\d))?", text)
    if match:
        family, start, end = match.groups()
        return f"{family}{start}-{family}{end}" if end else f"{family}{start}"
    return text


@dataclass(frozen=True)
class ParsedValue:
    """Parsed numeric value plus ILCD missing-value state."""

    value: float | None
    status: ValueStatus
    raw: str


def parse_epd_value(value: object) -> ParsedValue:
    """Parse EPD decimal commas, scientific notation, and status tokens."""

    raw = normalize_text(value)
    status = MISSING_STATUSES.get(raw.casefold())
    if status:
        return ParsedValue(None, status, raw)

    compact = raw.replace(" ", "")
    match = re.search(r"[-+]?\d[\d.,]*(?:[eE][-+]?\d+)?", compact)
    if not match:
        return ParsedValue(None, "missing", raw)
    number = match.group(0).rstrip(".,")
    exponent_match = re.search(r"[eE][-+]?\d+$", number)
    exponent = exponent_match.group(0) if exponent_match else ""
    mantissa = number[: exponent_match.start()] if exponent_match else number
    if "," in mantissa and "." in mantissa:
        decimal = "," if mantissa.rfind(",") > mantissa.rfind(".") else "."
        thousands = "." if decimal == "," else ","
        mantissa = mantissa.replace(thousands, "").replace(decimal, ".")
    elif "," in mantissa:
        mantissa = mantissa.replace(",", ".")
    try:
        return ParsedValue(float(mantissa + exponent), "value", raw)
    except ValueError:
        return ParsedValue(None, "missing", raw)


def units_compatible(raw_unit: object, canonical_unit: object) -> bool:
    """Compare unit spellings while tolerating EPD typography differences."""

    raw = normalized_key(raw_unit).replace("equivalent", "eq").replace("eqv", "eq")
    canonical = normalized_key(canonical_unit).replace("equivalent", "eq").replace("eqv", "eq")
    if not raw or not canonical:
        return False
    if raw == canonical or raw in canonical or canonical in raw:
        return True
    if {raw, canonical} <= {"unitless", "dimensionless", "dimensionslos"}:
        return True
    families = ("kg", "mol", "mj", "m3", "ctue", "ctuh", "kbq", "diseaseincidence")
    if any(raw.startswith(family) and canonical.startswith(family) for family in families):
        return True
    signatures = ["co2", "cfc11", "so2", "po4", "nmvoc", "sbeq", "ctue", "ctuh", "mj"]
    return any(token in raw and token in canonical for token in signatures)
