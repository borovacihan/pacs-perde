import pytest

from backend.app import jobs
from backend.app.storage import db


@pytest.mark.parametrize("modality", ["RTPLAN", "RTSTRUCT", "REG", "SR"])
@pytest.mark.parametrize("mode", ["auto", "review"])
def test_job_with_non_image_dicom_fails_without_reaching_ocr(
    monkeypatch, tmp_path, modality, mode
):
    class StudyClient:
        def get_study_instances(self, study_id):
            return [
                {"ID": "image", "ParentSeries": "image-series"},
                {"ID": "document", "ParentSeries": "document-series"},
            ]

        def get_instance_tags(self, instance_id):
            if instance_id == "image":
                return {"Rows": "100", "Columns": "120"}
            return {"Modality": modality}

    ocr_calls = []
    monkeypatch.setattr(jobs, "OrthancClient", StudyClient)
    monkeypatch.setattr(jobs, "load_profile", lambda name: {"ocr": {}})
    monkeypatch.setattr(
        jobs, "detect_ocr_mask_regions", lambda *args: ocr_calls.append(args) or [],
    )
    monkeypatch.setattr(jobs, "cleanup_duplicate_jobs", lambda job_id: None)
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.db")
    db.init_db()
    db.create_job_record("job", mode, "profile", "study", ["study"])

    jobs.process_job("job")

    job = db.get_job_record("job")
    assert job["status"] == "failed"
    assert "image pixels" in job["error_message"]
    assert ocr_calls == []
    assert db.get_job_detections("job") == []
    assert db.get_job_outputs("job") == []


@pytest.mark.parametrize("approved", [True, False])
def test_legacy_non_image_review_fails_without_applying_or_exporting(
    monkeypatch, tmp_path, approved
):
    class DocumentClient:
        def get_instance_tags(self, instance_id):
            return {"Modality": "RTPLAN"}

    writes = []
    monkeypatch.setattr(jobs, "OrthancClient", DocumentClient)
    monkeypatch.setattr(jobs, "load_profile", lambda name: {"ocr": {}})
    monkeypatch.setattr(
        jobs, "apply_pixel_masking_to_resource",
        lambda **kwargs: writes.append(kwargs) or "unexpected-output",
    )
    monkeypatch.setattr(jobs, "pre_generate_exports", lambda job_id: None)
    monkeypatch.setattr(jobs, "cleanup_duplicate_jobs", lambda job_id: None)
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.db")
    db.init_db()
    db.create_job_record("job", "review", "profile", "instance", ["document"])
    db.insert_detection(
        "job", "document", 0, 1024, 1024, 0, 0, 1024, 80,
        None, 1.0, "fixed-zone-top", approved=int(approved),
    )

    jobs.apply_approved_detections("job")

    job = db.get_job_record("job")
    assert job["status"] == "failed"
    assert "image pixels" in job["error_message"]
    assert writes == []
    assert db.get_job_outputs("job") == []
