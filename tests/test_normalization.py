from epd_extractor.normalization import normalize_module, parse_epd_value, units_compatible


def test_number_and_status_parsing():
    assert parse_epd_value("2,59E-01").value == 0.259
    assert parse_epd_value("1.234,5").value == 1234.5
    assert parse_epd_value("MND").status == "MND"
    assert parse_epd_value("INA").status == "INA"


def test_module_and_unit_normalization():
    assert normalize_module("A1-3") == "A1-A3"
    assert normalize_module("A1 - A3") == "A1-A3"
    assert normalize_module("Tot. A1 - A3") == "A1-A3"
    assert normalize_module("Total A1-A3") == "A1-A3"
    assert normalize_module("C4") == "C4"
    assert units_compatible("kg CO₂ eq.", "kg CO2 eqv.")
    assert units_compatible("kg (PO4)3- eq", "kg P eqv.")
