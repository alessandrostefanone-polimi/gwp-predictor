from epd_extractor.indicators import IndicatorRegistry, detect_profile


def test_catalogs_load_and_keep_profile_specific_uuids():
    a1 = IndicatorRegistry("en15804-a1")
    ef30 = IndicatorRegistry("en15804-a2-ef30")
    ef31 = IndicatorRegistry("en15804-a2-ef31")

    assert len(a1.definitions) == 25
    assert len(ef30.definitions) == 37
    assert len(ef31.definitions) == 37
    assert ef30.match("GWP-total").uuid == "6a37f984-a4b3-458a-a20a-64418c145fa2"
    assert ef31.match("GWP-total").uuid == "a7ea142a-9749-11ed-a8fc-0242ac120002"


def test_registry_matches_ocr_spacing_aliases_and_merged_units():
    registry = IndicatorRegistry("en15804-a2-ef30")

    assert registry.match("EP- freshwate r").code == "EP-freshwater"
    assert registry.match("ADP-mineral&metals").code == "ADPE"
    assert registry.match("ADP-minerals&metals*").code == "ADPE"
    assert registry.match("ADP-fossil*").code == "ADPF"
    assert registry.match("SM kg").code == "SM"
    assert registry.match("Use of secondary material").code == "SM"
    assert registry.match("Materials for recycling").code == "MFR"
    assert registry.match("Renewable primary energy as energy carrier").code == "PERE"
    assert registry.match("Non-renewable primary energy as energy carrier").code == "PENRE"
    assert registry.match("RSF MJ net calorific value").code == "RSF"


def test_profile_detection_distinguishes_a1_from_a2():
    assert detect_profile("GWP ODP AP EP")[0] == "en15804-a1"
    profile, warnings = detect_profile("GWP-total GWP-fossil EP-marine WDP")
    assert profile == "en15804-a2-ef30"
    assert warnings
