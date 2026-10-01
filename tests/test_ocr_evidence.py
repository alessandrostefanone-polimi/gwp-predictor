from types import SimpleNamespace as NS

import numpy as np
import pytest

from epd_extractor.indicators import IndicatorRegistry, detect_profile
from epd_extractor.models import OcrReading
from epd_extractor.ocr_evidence import (
    _header_label,
    needs_numeric_verification,
    read_rotated_headers,
    resolve_numeric_readings,
)
from epd_extractor.product_context import clean_product_label, complete_product_label


@pytest.mark.parametrize(
    "texts,expected",
    [
        (["SuperB", "CEM I 52,5 R"], "CEM I 52,5 R SuperB"),
        (["42,5 R SR", "CEM IV/A (P-V)"], "CEM IV/A (P-V) 42,5 R SR"),
        (["SR", "CEM IV/A (P-V) 42,5 R"], "CEM IV/A (P-V) 42,5 R SR"),
        (["\u0160uperB", "CEM II/A-LL 52,5 R"], "CEM II/A-LL 52,5 R SuperB"),
        (["PRONTAPRESA", "BASE"], "BASE PRONTAPRESA"),
        (["42,5 R"], None),
        (["H525 WER"], None),
    ],
)
def test_rotated_header_preserves_family_grade_and_suffix(texts, expected):
    assert _header_label(texts) == expected
    if expected:
        assert complete_product_label(expected)


def test_header_read_restores_detection_after_numeric_recognition():
    calls = []

    def engine(image, **kwargs):
        calls.append(kwargs)
        return NS(txts=["CEM I 52,5 R"], scores=[0.99])

    assert read_rotated_headers(engine, np.zeros((500, 500, 3)), [100, 200], 400) == [
        "CEM I 52,5 R",
        "CEM I 52,5 R",
    ]
    assert all(c == dict(use_det=True, use_cls=True, use_rec=True) for c in calls)


def test_conflicting_header_orientations_abstain():
    outputs = iter(["CEM I 52,5 R", "CEM I 42,5 R"] * 2)

    def engine(image, **kwargs):
        return NS(txts=[next(outputs)], scores=[0.99])

    assert read_rotated_headers(engine, np.zeros((500, 500, 3)), [100, 200], 400) == [None, None]


def test_numeric_pixel_correction_preserves_original_and_requires_agreement():
    readings = [OcrReading(text="0,93", confidence=0.99, render_scale=scale) for scale in (3, 4)]
    result = resolve_numeric_readings("063", 0.98, readings)
    assert needs_numeric_verification("063", 0.98)
    assert result.status == "corrected"
    assert result.original_text == "063"
    assert result.selected_text == "0,93"
    readings[1].text = "0,63"
    uncertain = resolve_numeric_readings("063", 0.98, readings)
    assert uncertain.status == "uncertain"
    assert uncertain.selected_text is None


def test_profile_requires_document_evidence_and_detects_ocr_abbreviations():
    assert detect_profile("results PERE PERM")[0] is None
    assert detect_profile("EN 15804+A1\nGWP,total GWP,fossil")[0] is None
    assert detect_profile("GWP,t GWP, f GWP, b EP, m")[0] == "en15804-a2-ef30"
    assert IndicatorRegistry("en15804-a2-ef30").match("PM[2]").code == "PM"


def test_caption_normalization_does_not_accept_bare_strength_class():
    assert clean_product_label("Table 4. Results by stage (1 ton PC Strand product)") == "PC Strand"
    assert not complete_product_label("42,5 R")
