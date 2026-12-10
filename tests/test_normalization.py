from epd_extractor.normalization import (
    extract_module_tokens,
    match_epd_unit,
    normalize_module,
    parse_epd_value,
    units_compatible,
)


def test_number_and_status_parsing():
    assert parse_epd_value("2,59E-01").value == 0.259
    assert parse_epd_value("1.234,5").value == 1234.5
    assert parse_epd_value("MND").status == "MND"


def test_wrapped_scientific_exponent_stays_one_value():
    assert parse_epd_value("7.94E- 10").value == 7.94e-10
    assert parse_epd_value("-2.17E-\n02").value == -0.0217
    assert parse_epd_value("7.94E- 10 3.63E-05").status == "missing"


def test_scalar_parser_rejects_multiple_merged_numbers():
    parsed = parse_epd_value("1,59E-01 4,95E-02")

    assert parsed.value is None
    assert parsed.status == "missing"
    assert extract_module_tokens("UNITÀ A1") == ["A1"]
    assert extract_module_tokens("A2 A3") == ["A2", "A3"]
    assert parse_epd_value("INA").status == "INA"


def test_module_and_unit_normalization():
    assert normalize_module("A1-3") == "A1-A3"
    assert normalize_module("A1 - A3") == "A1-A3"
    assert normalize_module("Tot. A1 - A3") == "A1-A3"
    assert normalize_module("Total A1-A3") == "A1-A3"
    assert normalize_module("C4") == "C4"
    assert units_compatible("kg CO₂ eq.", "kg CO2 eqv.")
    assert units_compatible("kg (PO4)3- eq", "kg P eqv.")


def test_unit_validation_rejects_embedded_values_and_wrong_epd_qualifiers():
    assert not units_compatible("m 3 3,23E+00", "m3")
    assert not units_compatible("kg CO2 eq.", "kg Sb-eqv.")
    assert not units_compatible("kg", "kg CO2 eqv.")

    match = match_epd_unit("m 3 3,23E+00", "m3")
    assert match is not None
    assert match.raw_unit == "m 3"
    assert match.embedded_values == ("3,23E+00",)


def test_unit_validation_accepts_epd_aliases_with_matching_dimensions():
    assert units_compatible("m³ deprived", "m3 world eqv.")
    assert units_compatible("kg R11 eq", "kg CFC 11 eqv.")
    assert units_compatible("mol H+ eq", "mol H+ eqv.")
