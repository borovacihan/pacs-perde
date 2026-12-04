from backend.app.masker.payload_builder import check_overlap, merge_boxes, build_mask_payload

def test_check_overlap():
    # Box A: [10, 10] -> [50, 50]
    # Box B: [45, 45] -> [80, 80]
    boxA = {"origin_x": 10, "origin_y": 10, "end_x": 50, "end_y": 50}
    boxB = {"origin_x": 45, "origin_y": 45, "end_x": 80, "end_y": 80}
    
    assert check_overlap(boxA, boxB, dist=6) is True
    
    # Far away box
    boxC = {"origin_x": 100, "origin_y": 100, "end_x": 150, "end_y": 150}
    assert check_overlap(boxA, boxC, dist=6) is False

def test_merge_boxes():
    boxes = [
        {"origin_x": 10, "origin_y": 10, "end_x": 50, "end_y": 50},
        {"origin_x": 45, "origin_y": 45, "end_x": 80, "end_y": 80},  # overlaps A
        {"origin_x": 200, "origin_y": 200, "end_x": 250, "end_y": 250} # separate
    ]
    
    merged = merge_boxes(boxes, dist=6, width=1000, height=1000)
    assert len(merged) == 2
    
    # Check A and B merged
    assert merged[0]["origin_x"] == 10
    assert merged[0]["origin_y"] == 10
    assert merged[0]["end_x"] == 80
    assert merged[0]["end_y"] == 80

def test_merge_boxes_clamping():
    boxes = [
        {"origin_x": -10, "origin_y": 10, "end_x": 50, "end_y": 1200} # out of bounds
    ]
    merged = merge_boxes(boxes, dist=6, width=1000, height=1000)
    assert len(merged) == 1
    assert merged[0]["origin_x"] == 0
    assert merged[0]["origin_y"] == 10
    assert merged[0]["end_x"] == 50
    assert merged[0]["end_y"] == 1000

def test_build_mask_payload():
    detections = {
        "inst1": [
            {"origin_x": 0, "origin_y": 0, "end_x": 100, "end_y": 50, "image_width": 1000, "image_height": 1000}
        ]
    }
    profile_metadata = {
        "replace": {
            "PatientName": "ANONYMIZED",
            "PatientID": "ANONYMIZED"
        },
        "remove": ["AccessionNumber"]
    }
    
    payload = build_mask_payload(detections, profile_metadata)
    
    assert payload["Force"] is True
    assert payload["KeepSource"] is True
    assert payload["Replace"]["PatientName"] == "ANONYMIZED"
    assert "AccessionNumber" in payload["Remove"]
    assert len(payload["MaskPixelData"]["Regions"]) == 1
    assert payload["MaskPixelData"]["Regions"][0]["Origin"] == [0, 0]
    assert payload["MaskPixelData"]["Regions"][0]["End"] == [100, 50]
    assert payload["MaskPixelData"]["Regions"][0]["TargetInstances"] == ["inst1"]
