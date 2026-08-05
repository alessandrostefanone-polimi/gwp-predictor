"""Versioned ILCD+EPD indicator registry and label matching."""

import csv
import re
from difflib import SequenceMatcher
from importlib.resources import files

from .models import IndicatorDefinition, IndicatorSuggestion
from .normalization import normalized_key, normalize_text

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
    "ETP-fw": ("ETP freshwater", "ETPfw"),
    "HTP-c": ("HTP cancer", "HTPc"),
    "HTP-nc": ("HTP non cancer", "HTPnc"),
    "ADPE": (
        "ADP elements",
        "ADP mineral metals",
        "ADP minerals metals",
        "ADP-mineral&metals",
        "ADP-minerals&metals",
        "ADP,e",
        "ADPM",
    ),
    "ADPF": ("ADP fossil", "ADP-fossil", "ADP,f"),
    "SQP": ("SOP", "Soil quality potential"),
    "FW": ("Use of net fresh water",),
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
            candidates = [definition.code, definition.name, *ALIASES.get(definition.code, ())]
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

        text = normalize_text(value).strip("* .:;")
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


def detect_profile(text: str) -> tuple[str, list[str]]:
    """Detect A1 versus A2; explain the unavoidable EF-version ambiguity."""

    key = normalized_key(text)
    a2_markers = ("gwptotal", "gwpfossil", "gwpbiogenic", "gwpluluc", "epmarine", "wdp")
    if any(marker in key for marker in a2_markers):
        return (
            "en15804-a2-ef30",
            [
                "Detected EN 15804+A2 indicators. PDF labels do not reliably distinguish "
                "EF 3.0 from EF 3.1; auto mode uses EF 3.0. Use --profile to override it."
            ],
        )
    return "en15804-a1", []
