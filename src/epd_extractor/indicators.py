"""Versioned ILCD+EPD indicator registry and label matching."""

import csv
import re
from difflib import SequenceMatcher
from importlib.resources import files

from .models import IndicatorDefinition, IndicatorSuggestion
from .normalization import normalize_text, normalized_key

PROFILE_FILES = {
    "en15804-a1": "en15804_a1.csv",
    "en15804-a2-ef30": "en15804_a2_ef30.csv",
    "en15804-a2-ef31": "en15804_a2_ef31.csv",
}
COMMON_FILE = "common_indicators.csv"

ALIASES: dict[str, tuple[str, ...]] = {
    "GWP": ("GWP total", "Global warming potential"),
    "GWP-total": ("GWP total", "GWPtotal", "GWP,t", "Global warming potential total"),
    "GWP-fossil": ("GWP fossil", "GWPfossil", "GWP,f"),
    "GWP-biogenic": ("GWP biogenic", "GWPbiogenic", "GWP,b"),
    "GWP-luluc": ("GWP luluc", "GWPluluc", "GWP,luluc"),
    "EP-freshwater": ("EP freshwater", "EP fresh water", "EP-fw", "EP,f"),
    "EP-marine": ("EP marine", "EP,m"),
    "EP-terrestrial": ("EP terrestrial", "EP,t"),
    "ETP-fw": ("ETP freshwater", "ETPfw", "Eco-toxicity freshwater"),
    "HTP-c": ("HTP cancer", "HTPc", "Human toxicity cancer effects"),
    "HTP-nc": (
        "HTP non cancer",
        "HTPnc",
        "Human toxicity non cancer effects",
    ),
    "PM": ("Particulate matter emission",),
    "IRP": ("Ionizing radiation human health",),
    "SQP": ("Land use", "SOP", "Soil quality potential"),
    "POCP": ("PCOP",),
    "ADPE": (
        "ADP elements",
        "ADP mineral metals",
        "ADP minerals metals",
        "ADP minerals and metals",
        "ADP-mineral&metals",
        "ADP-minerals&metals",
        "ADP,e",
        "ADPM",
    ),
    "ADPF": ("ADP fossil", "ADP-fossil", "ADP,f"),
    "FW": ("Use of net fresh water",),
    "PERE": ("Renewable primary energy as energy carrier",),
    "PERM": ("Renewable primary energy resources as material utilization",),
    "PERT": ("Total use of renewable primary energy resources",),
    "PENRE": ("Non-renewable primary energy as energy carrier",),
    "PENRM": (
        "Non-renewable primary energy as material utilization",
        "Non-renewable primary energy resources as material utilization",
    ),
    "PENRT": ("Total use of non-renewable primary energy resources",),
}


class IndicatorRegistry:
    """Canonical definitions and conservative aliases for one profile."""

    def __init__(self, profile: str):
        if profile not in PROFILE_FILES:
            raise ValueError(f"Unsupported indicator profile: {profile}")
        self.profile = profile
        self.common_definitions = self._load(COMMON_FILE)
        self.impact_definitions = self._load(PROFILE_FILES[profile])
        self.definitions = self.common_definitions + self.impact_definitions
        self._keys: dict[str, IndicatorDefinition] = {}
        for definition in self.definitions:
            # Catalog names conventionally end in their acronym, for example
            # ``Use of secondary material (SM)``. EPD tables frequently omit that
            # suffix, so both forms are authoritative aliases rather than fuzzy guesses.
            name_without_code = re.sub(
                rf"\s*\({re.escape(definition.code)}\)\s*$",
                "",
                definition.name,
                flags=re.IGNORECASE,
            )
            candidates = [
                definition.code,
                definition.name,
                name_without_code,
                *ALIASES.get(definition.code, ()),
            ]
            for candidate in candidates:
                self._keys[normalized_key(candidate)] = definition

    def _load(self, filename: str) -> list[IndicatorDefinition]:
        resource = files("epd_extractor.data").joinpath(filename)
        with resource.open("r", encoding="utf-8", newline="") as stream:
            rows = csv.DictReader(stream)
            return [
                IndicatorDefinition(
                    code=row["code"],
                    uuid=row["uuid"],
                    version=row["version"] or None,
                    name=row["name"],
                    unit=row["unit"],
                    unit_group_uuid=row["unit_group_uuid"],
                    profile=self.profile,
                )
                for row in rows
                if row.get("code")
            ]

    def match(self, value: object) -> IndicatorDefinition | None:
        """Match a complete table cell to one catalog indicator."""

        text = re.sub(r"\s*\[\d+\]", "", normalize_text(value)).strip("* .:;")
        key = normalized_key(text)
        if key in self._keys:
            return self._keys[key]
        # Docling occasionally merges a short indicator header with its unit,
        # for example "SM kg" or "RSF MJ net calorific value".
        for definition in self.definitions:
            code_key = normalized_key(definition.code)
            unit_key = normalized_key(definition.unit).replace("eqv", "eq")
            suffix = key[len(code_key) :] if key.startswith(code_key) else ""
            if suffix and (unit_key in suffix or suffix.startswith(unit_key[:2])):
                return definition
        parenthetical = re.findall(r"\(([^()]*)\)", text)
        if parenthetical:
            match = self._keys.get(normalized_key(parenthetical[-1]))
            if match:
                return match
        return None

    def with_aliases(self, aliases: dict[str, str]) -> "IndicatorRegistry":
        """Return an isolated registry extended with explicit label-to-code aliases."""

        extended = IndicatorRegistry(self.profile)
        by_code = {definition.code: definition for definition in extended.definitions}
        for label, code in aliases.items():
            if definition := by_code.get(code):
                extended._keys[normalized_key(label)] = definition
        return extended

    def suggest(
        self, value: object, *, limit: int = 3, min_score: float = 0.72
    ) -> list[IndicatorSuggestion]:
        """Return fuzzy catalog candidates without treating them as matches."""

        key = normalized_key(value)
        if len(key) < 3:
            return []
        scores: dict[str, tuple[IndicatorDefinition, float]] = {}
        for candidate_key, definition in self._keys.items():
            if not candidate_key:
                continue
            score = SequenceMatcher(None, key, candidate_key).ratio()
            previous = scores.get(definition.code)
            if score >= min_score and (previous is None or score > previous[1]):
                scores[definition.code] = (definition, score)
        ranked = sorted(scores.values(), key=lambda item: (-item[1], item[0].code))[:limit]
        return [
            IndicatorSuggestion(code=definition.code, name=definition.name, score=score)
            for definition, score in ranked
        ]

    def count_matches(self, text: str) -> int:
        """Count distinct catalog codes present in page text."""

        compact = normalized_key(text)
        return len(
            {
                definition.code
                for definition in self.definitions
                if len(normalized_key(definition.code)) >= 3
                and normalized_key(definition.code) in compact
            }
        )

    def find_mentions(self, text: str) -> set[str]:
        """Find indicators named in document text without requiring numeric extraction."""

        mentions: set[str] = set()
        for raw_line in text.splitlines():
            line = re.sub(r"^#{1,6}\s*", "", normalize_text(raw_line))
            for segment in re.split(r"\s*\|\s*", line):
                candidate = segment.strip(" *_`|:;.")
                if definition := self.match(candidate):
                    mentions.add(definition.code)
        return mentions


def detect_profile(text: str) -> tuple[str | None, list[str]]:
    """Detect A1 versus A2; explain the unavoidable EF-version ambiguity."""

    key = normalized_key(text)
    a2_markers = ("gwptotal", "gwpfossil", "gwpbiogenic", "gwpluluc", "epmarine", "wdp")
    explicit_a2 = bool(re.search(r"EN\s*15804[^\n]{0,35}\+\s*A2\b", text, re.I))
    explicit_a1 = bool(re.search(r"EN\s*15804[^\n]{0,35}\+\s*A1\b", text, re.I))
    a2_labels = any(marker in key for marker in a2_markers) or bool(
        re.search(r"\b(?:GWP\s*[,\-]\s*(?:t|f|b|luluc)|EP\s*[,\-]\s*(?:f|m|t))\b", text, re.I)
    )
    if explicit_a1 and not explicit_a2 and a2_labels:
        return None, ["Conflicting profile evidence: EN 15804+A1 declaration and A2 indicators."]
    if explicit_a2 or a2_labels:
        return (
            "en15804-a2-ef30",
            [
                "Detected EN 15804+A2 indicators. PDF labels do not reliably distinguish "
                "EF 3.0 from EF 3.1; auto mode uses EF 3.0. Use --profile to override it."
            ],
        )
    if explicit_a1 or re.search(r"\bGWP\b", text, re.I):
        return "en15804-a1", []
    return None, ["Insufficient document evidence to determine the EN 15804 profile."]
