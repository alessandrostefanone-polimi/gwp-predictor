"""Text, number, module, and unit normalization helpers."""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from pint import UnitRegistry

from .models import ValueStatus

MODULE_RE = re.compile(
    r"^(?:A[1-5](?:\s*-\s*A?[1-5])?|B[1-7](?:\s*-\s*B?[1-7])?"
    r"|C[1-4](?:\s*-\s*C?[1-4])?|D)$",
    re.IGNORECASE,
)
MODULE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:A[1-5](?:\s*-\s*A?[1-5])?"
    r"|B[1-7](?:\s*-\s*B?[1-7])?"
    r"|C[1-4](?:\s*-\s*C?[1-4])?|D)(?![A-Za-z0-9])",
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

    text = unicodedata.normalize("NFKC", str(value or "")).replace("\u00a0", " ")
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


def extract_module_tokens(value: object) -> list[str]:
    """Extract complete lifecycle-module labels from a merged header cell."""

    return [
        module
        for match in MODULE_TOKEN_RE.finditer(normalize_text(value))
        if (module := normalize_module(match.group(0))) is not None
    ]


@dataclass(frozen=True)
class ParsedValue:
    """Parsed numeric value plus ILCD missing-value state."""

    value: float | None
    status: ValueStatus
    raw: str


@dataclass(frozen=True)
class EpdUnitMatch:
    """A validated unit fragment and the cell content surrounding it."""

    raw_unit: str
    residual: str
    physical_unit: str
    qualifier: str | None

    @property
    def embedded_values(self) -> tuple[str, ...]:
        """Return EPD values accidentally merged into the unit cell."""

        return tuple(extract_epd_value_tokens(self.residual))


@dataclass(frozen=True)
class _UnitSignature:
    physical_unit: str
    qualifier: str | None


_EPD_VALUE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:MND|MNR|INA|AGG|N/A|NA|ND|--|"
    r"[-+]?\d[\d.,]*(?:[eE]\s*[-+]?\s*\d+)?|-)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

_EQUIVALENT = r"(?:eq(?:uiv(?:alent)?)?v?\.?)"
_QUALIFIER_PATTERNS: dict[str, str] = {
    "co2": rf"\(?\s*co\s*2\s*\)?\s*-?\s*{_EQUIVALENT}",
    "cfc11": rf"(?:cfc\s*-?\s*11|r\s*-?\s*11)\s*-?\s*{_EQUIVALENT}",
    "so2": rf"so\s*2\s*-?\s*{_EQUIVALENT}",
    "p": rf"(?:(?:\(?\s*po\s*4\s*\)?\s*3?\s*-?)|phosphate|p)\s*-?\s*{_EQUIVALENT}",
    "n": rf"n\s*-?\s*{_EQUIVALENT}",
    "nmvoc": rf"nmvoc\s*-?\s*{_EQUIVALENT}",
    "ethene": rf"ethene\s*-?\s*{_EQUIVALENT}",
    "sb": rf"sb\s*-?\s*{_EQUIVALENT}",
    "hplus": rf"h\s*\+?\s*-?\s*{_EQUIVALENT}",
    "u235": rf"u\s*-?\s*235\s*-?\s*{_EQUIVALENT}",
    "water": rf"(?:world\s*-?\s*{_EQUIVALENT}|deprived)",
}

_BASE_PATTERNS: dict[str, str] = {
    "kilogram": r"kg",
    "mole": r"mol",
    "megajoule": r"mj",
    "meter ** 3": r"m\s*3",
    "kilobecquerel": r"kbq",
    "ctue": r"ctue",
    "ctuh": r"ctuh",
    "disease_incidence": r"disease\s*incidence",
    "dimensionless": r"(?:unitless|dimensionless|dimensionslos)",
}


@lru_cache(maxsize=1)
def _unit_registry() -> UnitRegistry:
    """Build the shared Pint registry, including non-SI EPD reference units."""

    registry = UnitRegistry()
    registry.define("ctue = [comparative_toxic_unit_ecosystems]")
    registry.define("ctuh = [comparative_toxic_unit_humans]")
    registry.define("disease_incidence = [disease_incidence]")
    return registry


def _unit_signature(value: object) -> _UnitSignature | None:
    key = normalized_key(value).replace("equivalent", "eq").replace("eqv", "eq")
    if not key:
        return None
    if key.startswith("diseaseincidence"):
        return _UnitSignature("disease_incidence", None)
    if key.startswith(("unitless", "dimensionless", "dimensionslos")):
        return _UnitSignature("dimensionless", None)
    if key.startswith("ctue"):
        return _UnitSignature("ctue", None)
    if key.startswith("ctuh"):
        return _UnitSignature("ctuh", None)
    if key.startswith("kbq"):
        return _UnitSignature("kilobecquerel", "u235" if "u235" in key else None)
    if key.startswith("mj"):
        return _UnitSignature("megajoule", None)
    if key.startswith("m3"):
        qualifier = "water" if "world" in key or "deprived" in key else None
        return _UnitSignature("meter ** 3", qualifier)
    if key.startswith("mol"):
        tail = key[3:].removesuffix("eq")
        qualifier = "hplus" if tail.startswith("h") else "n" if tail.startswith("n") else None
        return _UnitSignature("mole", qualifier)
    if not key.startswith("kg"):
        return None

    tail = key[2:].removesuffix("eq")
    aliases = (
        (("co2",), "co2"),
        (("cfc11", "r11"), "cfc11"),
        (("so2",), "so2"),
        (("po4", "phosphate", "p"), "p"),
        (("nmvoc",), "nmvoc"),
        (("ethene",), "ethene"),
        (("sb",), "sb"),
        (("n",), "n"),
    )
    qualifier = next(
        (
            canonical
            for spellings, canonical in aliases
            if any(tail.startswith(item) for item in spellings)
        ),
        None,
    )
    return _UnitSignature("kilogram", qualifier)


def extract_epd_value_tokens(value: object) -> list[str]:
    """Return complete numeric/status tokens without parsing digits inside labels or units."""

    return [match.group(0) for match in _EPD_VALUE_TOKEN_RE.finditer(normalize_text(value))]


def match_epd_unit(raw_unit: object, canonical_unit: object) -> EpdUnitMatch | None:
    """Locate and dimensionally validate the expected EPD unit within one cell."""

    raw = normalize_text(raw_unit)
    expected = _unit_signature(canonical_unit)
    if not raw or expected is None:
        return None
    qualifier_pattern = _QUALIFIER_PATTERNS.get(expected.qualifier or "")

    # Pint supplies the physical-dimensional check; the qualifier remains an
    # EPD semantic tag because kg CO2-eq and kg Sb-eq are dimensionally identical.
    registry = _unit_registry()
    expected_unit = registry.parse_units(expected.physical_unit)
    matched: tuple[re.Match[str], str] | None = None
    for physical_unit, base_pattern in _BASE_PATTERNS.items():
        pattern = rf"(?<![A-Za-z0-9_]){base_pattern}"
        if qualifier_pattern:
            pattern += rf"\s*{qualifier_pattern}"
        pattern += r"(?![A-Za-z0-9_])"
        candidate = re.search(pattern, raw, flags=re.IGNORECASE)
        if candidate is None:
            continue
        actual_unit = registry.parse_units(physical_unit)
        if actual_unit.dimensionality != expected_unit.dimensionality:
            continue
        conversion_factor = (1 * actual_unit).to(expected_unit).magnitude
        if conversion_factor != 1:
            continue
        matched = candidate, physical_unit
        break
    if matched is None:
        return None
    match, physical_unit = matched

    residual = normalize_text(f"{raw[: match.start()]} {raw[match.end() :]}")
    if expected.qualifier is None:
        residual_key = normalized_key(residual)
        qualifier_tokens = ("co2", "cfc11", "r11", "so2", "po4", "nmvoc", "ethene", "sb")
        if any(token in residual_key for token in qualifier_tokens):
            return None
    return EpdUnitMatch(
        raw_unit=normalize_text(match.group(0)),
        residual=residual,
        physical_unit=physical_unit,
        qualifier=expected.qualifier,
    )


def parse_epd_value(value: object) -> ParsedValue:
    """Parse EPD decimal commas, scientific notation, and status tokens."""

    raw = normalize_text(value)
    status = MISSING_STATUSES.get(raw.casefold())
    if status:
        return ParsedValue(None, status, raw)

    tokens = extract_epd_value_tokens(raw)
    # A scalar parser must never concatenate adjacent scientific-notation values.
    # Callers that understand table geometry can split and align the tokens first.
    if len(tokens) != 1:
        return ParsedValue(None, "missing", raw)

    compact = tokens[0].replace(" ", "")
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
    """Validate physical dimensionality and the indicator-specific EPD qualifier."""

    match = match_epd_unit(raw_unit, canonical_unit)
    return match is not None and not match.embedded_values
