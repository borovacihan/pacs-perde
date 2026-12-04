from backend.app.jobs import load_profile

def test_load_default_profile():
    profile = load_profile("research-deid-v1")
    assert profile is not None
    assert profile["profile_id"] == "research-deid-v1"
    assert "zones" in profile
    assert "metadata" in profile
    assert "mask" in profile
    
    # Check zones
    zones = profile["zones"]
    assert zones["top_band_ratio"] == 0.18
    assert zones["bottom_band_ratio"] == 0.15
    assert zones["left_band_ratio"] == 0.18
    assert zones["right_band_ratio"] == 0.18
    
    # Check metadata anonymize targets
    metadata = profile["metadata"]
    assert metadata["use_anonymize_route"] is True
    assert metadata["replace"]["PatientName"] == "ANONYMIZED"
    assert "AccessionNumber" in metadata["remove"]
