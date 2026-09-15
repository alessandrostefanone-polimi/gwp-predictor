from decimal import Decimal

from epd_benchmark.adapters.epditaly import EpdItalyAdapter


def _summary():
    return {
        "uuid": "6bab315b-4a3c-4c97-9d55-b01ccf2be190",
        "name": "Example product",
        "version": "01.00.000",
        "regNo": "EPDITALY0001",
        "owner": "Example owner",
        "compliance": [{"name": "EN 15804+A2"}],
    }


def _dataset():
    return {
        "modellingAndValidation": {
            "dataSourcesTreatmentAndRepresentativeness": {
                "useAdviceForDataSet": [{"value": "Declared modules: A1-A3, C1-C4 and D"}],
                "other": {
                    "anies": [
                        {
                            "value": {
                                "resourceURLs": [
                                    "https://node.epditaly.it/resource/sources/source-id/"
                                    "https://www.epditaly.it/files/example.pdf?version=01.00.000"
                                ]
                            }
                        }
                    ]
                },
            }
        },
        "LCIAResults": {
            "LCIAResult": [
                {
                    "referenceToLCIAMethodDataSet": {
                        "refObjectId": "6a37f984-a4b3-458a-a20a-64418c145fa2",
                        "shortDescription": [
                            {"lang": "en", "value": "Global Warming Potential - total (GWP-total)"}
                        ],
                    },
                    "other": {
                        "anies": [
                            {"module": "A1", "value": "100.000000000000"},
                            {"module": "A2", "value": "20.000000000000"},
                            {"module": "B1", "value": "0.000000000000"},
                            {
                                "name": "referenceToUnitGroupDataSet",
                                "value": {"shortDescription": [{"value": "kg CO2 eqv."}]},
                            },
                        ]
                    },
                }
            ]
        },
        "exchanges": {
            "exchange": [
                {
                    "referenceToFlowDataSet": {
                        "refObjectId": "20f32be5-0398-4288-9b6d-accddd195317",
                        "shortDescription": [
                            {"lang": "en", "value": "Use of renewable primary energy (PERE)"}
                        ],
                    },
                    "other": {"anies": [{"module": "A1", "value": "42.5"}]},
                },
                {
                    "referenceToFlowDataSet": {
                        "refObjectId": "3cf952c8-f3a4-461d-8c96-96456ca62246",
                        "shortDescription": [
                            {"lang": "en", "value": "Use of net fresh water (FW)"}
                        ],
                    },
                    "other": {
                        "anies": [
                            {"module": "A1", "value": "0.000000000000"},
                            {"module": "A2", "value": "0.000000000000"},
                        ]
                    },
                },
            ]
        },
    }


def test_builds_record_from_official_nested_pdf_url():
    adapter = EpdItalyAdapter()
    record = adapter.build_record(_summary(), _dataset())

    assert record.profile == "en15804-a2-ef30"
    assert record.pdf_url == "https://www.epditaly.it/files/example.pdf?version=01.00.000"
    assert record.pdf_version == "01.00.000"
    assert record.revision_match is True
    assert record.manufacturer == "Example owner"
    assert record.registration_number == "EPDITALY0001"


def test_builds_richer_reference_product_identity_metadata():
    dataset = _dataset()
    dataset["processInformation"] = {
        "dataSetInformation": {
            "name": {"baseName": [{"lang": "en", "value": "Base Prontapresa"}]}
        },
        "quantitativeReference": {"referenceToReferenceFlow": [99]},
        "geography": {"locationOfOperationSupplyOrProduction": {"location": "IT"}},
        "technology": {
            "technologicalApplicability": [
                {"lang": "en", "value": "Binders — Base Prontapresa"}
            ]
        },
    }
    dataset["exchanges"]["exchange"].append(
        {
            "dataSetInternalID": 99,
            "referenceFlow": True,
            "referenceToFlowDataSet": {
                "shortDescription": [{"lang": "en", "value": "1 t Base Prontapresa"}]
            },
            "flowProperties": [
                {"referenceFlowProperty": True, "referenceUnit": "kg"}
            ],
        }
    )

    record = EpdItalyAdapter().build_record(_summary(), dataset)

    assert record.reference_product == "1 t Base Prontapresa"
    assert record.declared_unit == "kg"
    assert record.geography == "IT"
    assert "Base Prontapresa" in record.product_names


def test_normalizes_impact_and_inventory_values_and_filters_undeclared_modules():
    adapter = EpdItalyAdapter()
    record = adapter.build_record(_summary(), _dataset())
    values, warnings = adapter.normalize_ground_truth(record, _dataset())

    assert warnings == []
    assert {(item.indicator_code, item.module) for item in values} == {
        ("GWP-total", "A1"),
        ("GWP-total", "A2"),
        ("PERE", "A1"),
        ("FW", "A1"),
        ("FW", "A2"),
    }
    gwp = next(
        item
        for item in values
        if item.indicator_code == "GWP-total" and item.module == "A1"
    )
    assert gwp.value == Decimal("100.000000000000")
    assert gwp.unit == "kg CO2 eqv."
    assert {
        item.value for item in values if item.indicator_code == "FW"
    } == {Decimal("0.000000000000")}


def test_keeps_aggregate_value_when_all_component_modules_are_declared():
    dataset = _dataset()
    dataset["modellingAndValidation"]["dataSourcesTreatmentAndRepresentativeness"][
        "useAdviceForDataSet"
    ] = [{"value": "cradle to gate: A1, A2, A3"}]
    dataset["LCIAResults"]["LCIAResult"][0]["other"]["anies"] = [
        {"module": "A1-A3", "value": "120.000000000000"}
    ]
    record = EpdItalyAdapter().build_record(_summary(), dataset)

    values, _ = EpdItalyAdapter().normalize_ground_truth(record, dataset)

    aggregate = next(item for item in values if item.indicator_code == "GWP-total")
    assert aggregate.module == "A1-A3"
    assert aggregate.value == Decimal("120.000000000000")
