import os
from pathlib import Path

import pytest

from epd_extractor import extract_epd


@pytest.mark.pdf
@pytest.mark.skipif(not os.getenv("RUN_PDF_TESTS"), reason="Set RUN_PDF_TESTS=1 for Docling tests")
def test_pdf_08_extracts_all_a2_indicator_tables():
    result = extract_epd(
        Path("dataset/docs/08.pdf"), profile="en15804-a2-ef30", ocr="off"
    )
    codes = {item.indicator.code for item in result.results}
    assert {
        "GWP-total",
        "GWP-fossil",
        "AP",
        "WDP",
        "PERE",
        "SM",
        "RSF",
        "NRSF",
        "FW",
        "HWD",
        "MFR",
    } <= codes
    gwp = next(item for item in result.results if item.indicator.code == "GWP-total")
    assert gwp.page_no == 7
    assert len(gwp.values) == 28
