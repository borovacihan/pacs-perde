import pytest

from backend.app import jobs
from backend.app.storage import db


@pytest.mark.parametrize("entry_point", ["auto", "review", "approve"])
def test_multiframe_member_blocks_job_before_writing_to_orthanc(
    monkeypatch, tmp_path, entry_point
):
    class StudyClient:
        def get_study_instances(self, study_id):
            return [
                {"ID": "still", "ParentSeries": "single-frame-series"},
                {"ID": "cine", "ParentSeries": "multiframe-series"},
            ]

        def get_instance_tags(self, instance_id):
            tags = {"Columns": 120, "Rows": 100}
            if instance_id == "cine":
                tags["NumberOfFrames"] = "2"
            return tags

    writes = []
    monkeypatch.setattr(jobs, "OrthancClient", StudyClient)
    monkeypatch.setattr(jobs, "load_profile", lambda name: {"ocr": {}})
    monkeypatch.setattr(jobs, "detect_ocr_mask_regions", lambda *args: [])
    monkeypatch.setattr(
        jobs, "apply_pixel_masking_to_resource",
        lambda **kwargs: writes.append(kwargs) or "output-study",
    )
    monkeypatch.setattr(jobs, "pre_generate_exports", lambda job_id: None)
    monkeypatch.setattr(jobs, "cleanup_duplicate_jobs", lambda job_id: None)
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "multiframe.db")
    db.init_db()
    db.create_job_record(
        "job", "auto" if entry_point == "auto" else "review", "profile", "study", ["study"],
    )

    if entry_point == "approve":
        # A review created by an older version may contain a different,
        # single-frame member only. The entire study would still be exported.
        db.insert_detection(
            "job", "still", 0, 120, 100, 4, 8, 42, 22,
            "TEST PATIENT", 0.99, "peripheral-zone", approved=1,
        )
        jobs.apply_approved_detections("job")
    else:
        jobs.process_job("job")

    job = db.get_job_record("job")
    assert job["status"] == "failed"
    assert "multi-frame" in job["error_message"].lower()
    assert not writes
    assert not db.get_job_outputs("job")
