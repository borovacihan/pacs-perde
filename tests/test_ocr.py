import pytest
import numpy as np
from backend.app.ocr import preprocess, rules, regions

def test_scale_factors():
    scale_x, scale_y = preprocess.get_scale_factors(dicom_width=2000, dicom_height=1000, image_width=500, image_height=250)
    assert scale_x == 4.0
    assert scale_y == 4.0

def test_ocr_variant_builder_uses_primary_and_fallback_budgets():
    image = np.zeros((10, 10, 3), dtype=np.uint8)
    cfg = {
        "use_clahe": True,
        "use_adaptive_threshold": False,
        "upscale": 1.0,
        "max_variants": 2,
        "fallback_use_clahe": True,
        "fallback_use_adaptive_threshold": True,
        "fallback_upscale": 2.0,
        "fallback_max_variants": 3,
    }

    primary = preprocess.build_ocr_variants(image, cfg, phase="primary")
    fallback = preprocess.build_ocr_variants(image, cfg, phase="fallback")

    assert [v["name"] for v in primary] == ["gray", "clahe"]
    assert [v["name"] for v in fallback] == ["gray", "clahe", "adaptive"]

def test_normalize_text():
    assert rules.normalize_text("ÇİHAN şEN") == "cihan sen"
    assert rules.normalize_text("Hastane ADI") == "hastane adi"
    assert rules.normalize_text("ıişşğğççööüü") == "iissggccoouu"
    assert rules.normalize_text("") == ""

def test_fuzzy_match():
    # Test direct matches
    assert rules.fuzzy_match("John Doe", "John Doe")
    assert rules.fuzzy_match("JOHN DOE", "John Doe")
    
    # Test substring/partial
    assert rules.fuzzy_match("JOHN DOE", "DOE")
    assert rules.fuzzy_match("DOE", "JOHN DOE")
    
    # Test fuzzy close match
    assert rules.fuzzy_match("Jhn D0e", "John Doe", threshold=0.7)
    assert not rules.fuzzy_match("John Doe", "Jane Smith", threshold=0.7)

def test_should_mask_text():
    profile = {
        "ocr": {
            "confidence_threshold": 0.40
        }
    }
    dicom_tags = {
        "PatientName": "Doe John",
        "PatientID": "12345678",
        "AccessionNumber": "ACC9876"
    }
    
    # Check low confidence
    should, reason = rules.should_mask_text("Doe John", 0.30, dicom_tags, profile)
    assert not should
    
    # Check matching patient name
    should, reason = rules.should_mask_text("DOE JOHN", 0.90, dicom_tags, profile)
    assert should
    assert "PatientName" in reason
    
    # Check matching partial patient name
    should, reason = rules.should_mask_text("JOHN", 0.90, dicom_tags, profile)
    assert should
    assert "PatientName" in reason
    
    # Check matching sensitive word
    should, reason = rules.should_mask_text("HASTA GİRİŞ", 0.85, dicom_tags, profile)
    assert should
    assert "word-match" in reason
    
    # Check matching regex pattern (dates)
    should, reason = rules.should_mask_text("2026-05-21", 0.80, dicom_tags, profile)
    assert should
    assert "regex-match" in reason

def test_device_text_detection_is_permissive_for_logiq():
    profile = {
        "ocr": {
            "device_words": ["logiq", "logiq e9"]
        }
    }

    for text in ("LogIQ", "LOGIQ", "logiq e9"):
        should, reason = rules.is_device_text(text, profile)
        assert should
        assert "device" in reason

def test_bbox_to_region():
    bbox = [[10, 20], [50, 20], [50, 40], [10, 40]]
    region = regions.bbox_to_region(
        bbox=bbox,
        scale_x=2.0,
        scale_y=3.0,
        margin_px=5,
        dicom_width=1000,
        dicom_height=1000
    )
    
    # x: [10*2 - 5, 50*2 + 5] = [15, 105]
    # y: [20*3 - 5, 40*3 + 5] = [55, 125]
    assert region["origin_x"] == 15
    assert region["origin_y"] == 55
    assert region["end_x"] == 105
    assert region["end_y"] == 125

def test_device_region_margin_expands_small_label():
    bbox = [[373, 13], [433, 13], [433, 45], [373, 45]]
    normal = regions.bbox_to_region(
        bbox=bbox,
        scale_x=1.0,
        scale_y=1.0,
        margin_px=8,
        dicom_width=512,
        dicom_height=512
    )
    expanded = regions.bbox_to_region(
        bbox=bbox,
        scale_x=1.0,
        scale_y=1.0,
        margin_px=28,
        dicom_width=512,
        dicom_height=512
    )

    assert expanded["origin_x"] < normal["origin_x"]
    assert expanded["origin_y"] < normal["origin_y"]
    assert expanded["end_x"] > normal["end_x"]
    assert expanded["end_y"] > normal["end_y"]

def test_merge_and_clamp_regions():
    rects = [
        {"origin_x": 10, "origin_y": 10, "end_x": 30, "end_y": 30},
        {"origin_x": 25, "origin_y": 25, "end_x": 45, "end_y": 45}  # overlaps
    ]
    merged = regions.merge_and_clamp_regions(rects, merge_dist=5, dicom_width=100, dicom_height=100)
    assert len(merged) == 1
    assert merged[0]["origin_x"] == 10
    assert merged[0]["origin_y"] == 10
    assert merged[0]["end_x"] == 45
    assert merged[0]["end_y"] == 45

def test_select_sample_indices_uses_bounded_representative_samples():
    from backend.app.jobs import select_sample_indices

    assert select_sample_indices(0, 2) == []
    assert select_sample_indices(1, 2) == [0]
    assert select_sample_indices(67, 2) == [0, 33]
    assert select_sample_indices(67, 3) == [0, 33, 66]


@pytest.mark.parametrize("mode", ["review", "auto"])
def test_jobs_use_individual_boxes_for_same_size_images(monkeypatch, tmp_path, mode):
    from backend.app import jobs
    from backend.app.storage import db

    class StudyClient:
        def get_study_instances(self, study_id):
            return [
                {"ID": "first", "ParentSeries": "same-series"},
                {"ID": "shifted", "ParentSeries": "same-series"},
                {"ID": "clear", "ParentSeries": "same-series"},
            ]

        def get_instance_tags(self, instance_id):
            return {"Columns": 120, "Rows": 100}

    def detect(client, instance_id, tags, profile):
        if instance_id == "clear":
            return []
        x = {"first": 4, "shifted": 48}[instance_id]
        return [{
            "origin_x": x, "origin_y": 8, "end_x": x + 38, "end_y": 22,
            "text": "Patient", "confidence": .99, "reason": "peripheral-zone",
        }]

    monkeypatch.setattr(jobs, "OrthancClient", StudyClient)
    monkeypatch.setattr(jobs, "load_profile", lambda name: {"ocr": {"roi_protection": False}})
    monkeypatch.setattr(jobs, "detect_ocr_mask_regions", detect)
    applied = {}

    def apply(**kwargs):
        applied.update(kwargs["res_dets"])
        return "output-study", {"derived-instance": "0" * 64}

    monkeypatch.setattr(jobs, "apply_pixel_masking_to_resource", apply)
    monkeypatch.setattr(jobs, "verify_masked_resource", lambda *args: (True, []))
    monkeypatch.setattr(jobs, "pre_generate_exports", lambda job_id: None)
    monkeypatch.setattr(jobs, "cleanup_duplicate_jobs", lambda job_id: None)
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "review.db")
    db.init_db()
    db.create_job_record("job", mode, "profile", "study", ["study"])

    jobs.process_job("job")

    expected = {"first": 4, "shifted": 48}
    records = {d["instance_id"]: d["origin_x"] for d in db.get_job_detections("job")}
    assert records == expected
    job = db.get_job_record("job")
    assert job["processed_instances"] == 3
    if mode == "review":
        assert not applied
        assert job["status"] == "review_required"
    else:
        assert {instance_id: boxes[0]["origin_x"] for instance_id, boxes in applied.items() if boxes} == expected
        assert job["status"] == "completed"


def test_peripheral_ocr_keeps_measurements_and_masks_identity(monkeypatch):
    from backend.app import jobs

    class PreviewClient:
        def get_instance_preview(self, instance_id):
            return b"preview"

    image = np.empty((100, 200), dtype=np.uint8)
    monkeypatch.setattr(preprocess, "bytes_to_numpy_image", lambda data: image)
    monkeypatch.setattr(preprocess, "build_ocr_variants", lambda *a, **kw: [{"name": "gray", "image": image}])
    monkeypatch.setattr(jobs.reader, "get_reader", lambda *a, **kw: None)
    annotations = [
        ("15cm", 5, 18),
        ("D=1,00 cm", 44, 78),
        ("Patient ID: 123456", 110, 188),
    ]
    monkeypatch.setattr(jobs.reader, "detect_text", lambda *a, **kw: [
        {"text": text, "confidence": .98, "bbox": [(start, 3), (end, 3), (end, 17), (start, 17)]}
        for text, start, end in annotations
    ])
    profile = {"ocr": {"roi_protection": False}, "zones": {"top_band_ratio": .2}}

    detections = jobs.detect_ocr_mask_regions(PreviewClient(), "img", {"Rows": 100, "Columns": 200}, profile)

    assert [d["text"] for d in detections] == ["Patient ID: 123456"]
