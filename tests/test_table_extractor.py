from types import SimpleNamespace as NS

from epd_extractor.indicators import IndicatorRegistry
from epd_extractor.table_extractor import extract_indicators_from_table


def _cell(text, row, col, *, header=False, row_span=1, col_span=1):
    return NS(
        text=text,
        start_row_offset_idx=row,
        end_row_offset_idx=row + row_span,
        start_col_offset_idx=col,
        end_col_offset_idx=col + col_span,
        column_header=header,
    )


def _table(rows, header_rows=(0,), page_no=1):
    cells = [
        _cell(value, row_idx, col_idx, header=row_idx in header_rows)
        for row_idx, row in enumerate(rows)
        for col_idx, value in enumerate(row)
    ]
    return NS(
        data=NS(table_cells=cells, num_rows=len(rows), num_cols=len(rows[0])),
        prov=[NS(page_no=page_no)],
    )


def test_extracts_every_indicator_in_row_orientation():
    table = _table(
        [
            ["Parameter", "Unit", "A1", "A2", "A3"],
            ["GWP", "kg CO2-eqv.", "1.2", "2.3", "3.4"],
            ["ODP", "kg R11-eqv.", "1E-8", "2E-8", "MND"],
        ]
    )
    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a1"))

    assert {result.indicator.code for result in results} == {"GWP", "ODP"}
    gwp = next(result for result in results if result.indicator.code == "GWP")
    assert [item.value for item in gwp.values] == [1.2, 2.3, 3.4]
    assert gwp.alignment_repaired is False
    odp = next(result for result in results if result.indicator.code == "ODP")
    assert odp.values[-1].status == "MND"


def test_extracts_all_columns_and_scenarios():
    table = _table(
        [
            ["", "GWP-total", "AP"],
            ["", "kg CO2 eq", "mol H+ eq"],
            ["A1", "195", "1.02"],
            ["A2", "45.8", "1.60"],
            ["100% Recycling Scenario", "100% Recycling Scenario", "100% Recycling Scenario"],
            ["C1", "2.15", "0.003"],
            ["D", "311", "0.861"],
        ],
        header_rows=(0, 1),
        page_no=7,
    )
    results = extract_indicators_from_table(table, 4, IndicatorRegistry("en15804-a2-ef30"))

    assert {result.indicator.code for result in results} == {"GWP-total", "AP"}
    assert all(result.orientation == "column" for result in results)
    gwp = next(result for result in results if result.indicator.code == "GWP-total")
    assert len(gwp.values) == 4
    assert gwp.values[-1].scenario == "100% Recycling Scenario"


def test_rejects_percentage_contribution_table_without_unit():
    table = _table(
        [
            ["", "GWP-total", "AP"],
            ["A1-A3", "84.18%", "87.32%"],
            ["A4", "1.71%", "0.52%"],
        ]
    )
    assert not extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))


def test_extracts_columns_when_docling_merges_label_and_unit():
    table = _table(
        [
            ["", "SM kg", "RSF MJ net calorific value"],
            ["A1", "SM kg", "RSF MJ net calorific value"],
            ["A2", "2.5", "3.5"],
        ]
    )
    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))

    assert {result.indicator.code for result in results} == {"SM", "RSF"}
    sm = next(result for result in results if result.indicator.code == "SM")
    assert sm.values[0].module == "A1"
    assert sm.values[0].status == "missing"
    assert sm.values[1].value == 2.5


def test_extracts_product_dimension_from_multi_product_headers():
    table = _table(
        [
            ["Parameter", "Unit", "Product 10X2", "Product 20X2"],
            ["Parameter", "Unit", "A1-A3", "A1-A3"],
            ["GWP-total", "kg CO2 eq", "10", "20"],
        ],
        header_rows=(0, 1),
    )

    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))

    gwp = next(result for result in results if result.indicator.code == "GWP-total")
    assert [(value.module, value.product, value.value) for value in gwp.values] == [
        ("A1-A3", "Product 10X2", 10.0),
        ("A1-A3", "Product 20X2", 20.0),
    ]


def test_repairs_value_merged_into_unit_cell_when_module_count_is_exact():
    table = _table(
        [
            ["INDICATORI", "UNITÀ", "A1", "A2", "A3", "C1", "C2", "C3", "C4", "D"],
            [
                "FW",
                "m 3 3,23E+00",
                "",
                "1,02E-02",
                "3,45E-01",
                "5,87E-03",
                "7,57E-03",
                "3,80E-02",
                "8,48E-05",
                "-3,14E+00",
            ],
        ],
        page_no=11,
    )

    results = extract_indicators_from_table(table, 10, IndicatorRegistry("en15804-a2-ef30"))

    fw = next(result for result in results if result.indicator.code == "FW")
    assert fw.raw_unit == "m 3"
    assert fw.alignment_repaired is True
    assert [(value.module, value.value) for value in fw.values] == [
        ("A1", 3.23),
        ("A2", 0.0102),
        ("A3", 0.345),
        ("C1", 0.00587),
        ("C2", 0.00757),
        ("C3", 0.038),
        ("C4", 0.0000848),
        ("D", -3.14),
    ]


def test_repairs_shifted_cells_when_label_and_unit_are_merged():
    table = _table(
        [
            ["INDICATORI", "UNITÀ", "A1", "A2", "A3", "C1", "C2", "C3", "C4", "D"],
            [
                "PERM MJ",
                "1,83E+00",
                "7,53E-02",
                "",
                "2,55E-03",
                "3,02E-02",
                "6,58E-02",
                "1,13E+00",
                "3,75E-03",
                "-9,24E-01",
            ],
        ]
    )

    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))

    perm = next(result for result in results if result.indicator.code == "PERM")
    assert perm.raw_unit == "MJ"
    assert perm.alignment_repaired is True
    assert [(value.module, value.value) for value in perm.values[:3]] == [
        ("A1", 1.83),
        ("A2", 0.0753),
        ("A3", 0.00255),
    ]


def test_does_not_repair_a_genuinely_incomplete_row():
    table = _table(
        [
            ["INDICATORI", "UNITÀ", "A1", "A2", "A3"],
            ["FW", "m3", "", "1,02E-02", "3,45E-01"],
        ]
    )

    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))

    fw = next(result for result in results if result.indicator.code == "FW")
    assert fw.alignment_repaired is False
    assert [value.module for value in fw.values] == ["A2", "A3"]


def test_repairs_modules_and_values_merged_into_adjacent_cells():
    table = _table(
        [
            ["INDICATORI", "UNITÀ A1", "A2 A3", "C1", "C2", "C3", "C4", "", "D"],
            [
                "PERE",
                "MJ 6,21E+01",
                "1,59E-01 4,95E-02",
                "1,97E-01",
                "4,18E-01",
                "4,08E+00",
                "3,61E-03",
                "",
                "-1,12E+00",
            ],
        ],
        page_no=14,
    )

    results = extract_indicators_from_table(table, 19, IndicatorRegistry("en15804-a2-ef30"))

    pere = next(result for result in results if result.indicator.code == "PERE")
    assert pere.alignment_repaired is True
    assert [(value.module, value.value) for value in pere.values] == [
        ("A1", 62.1),
        ("A2", 0.159),
        ("A3", 0.0495),
        ("C1", 0.197),
        ("C2", 0.418),
        ("C3", 4.08),
        ("C4", 0.00361),
        ("D", -1.12),
    ]


def test_rejects_merged_numeric_row_when_header_cardinality_is_ambiguous():
    table = _table(
        [
            ["INDICATORI", "UNITÀ", "A1", "A2", "A3"],
            ["PERE", "MJ", "6,21E+01 1,59E-01", "4,95E-02", "1,97E-01"],
        ]
    )

    results = extract_indicators_from_table(table, 0, IndicatorRegistry("en15804-a2-ef30"))

    assert not any(result.indicator.code == "PERE" for result in results)
