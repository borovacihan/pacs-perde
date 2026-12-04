from backend.app.storage import db


def test_review_approvals_update_only_the_reviewed_job(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend.app import main

    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "approvals.db")
    monkeypatch.setattr(main, "apply_approved_detections", lambda job_id: None)
    db.init_db()
    db.create_job_record("review", "review", "profile", "study", ["study-a"])
    db.create_job_record("other", "review", "profile", "study", ["study-b"])
    db.complete_job_record("review", "review_required")
    keep = db.insert_detection("review", "instance-a", 0, 10, 10, 0, 0, 4, 4, None, 1, "ocr")
    skip = db.insert_detection("review", "instance-a", 0, 10, 10, 5, 5, 9, 9, None, 1, "ocr", approved=1)
    other = db.insert_detection("other", "instance-b", 0, 10, 10, 0, 0, 4, 4, None, 1, "ocr")

    response = TestClient(main.app, base_url="http://127.0.0.1").post("/pacs-perde/jobs/review/approve", json={
        "approvals": [
            {"detectionId": keep, "approved": True},
            {"detectionId": skip, "approved": False},
            {"detectionId": other, "approved": True},
        ],
    })

    assert response.status_code == 200
    assert [db.get_detection(det_id)["approved"] for det_id in (keep, skip, other)] == [1, 0, 0]


def test_clear_job_history_removes_local_queue_tables(monkeypatch, tmp_path):
    db_path = tmp_path / "pacs_perde_test.db"
    monkeypatch.setattr(db, "DATABASE_PATH", db_path)

    db.init_db()
    db.create_job_record(
        job_id="job-1",
        mode="review",
        profile="research-deid-v1",
        resource_type="study",
        resource_ids=["study-1"],
        requested_by="test",
    )
    db.insert_detection(
        job_id="job-1",
        instance_id="inst-1",
        frame_index=0,
        image_width=512,
        image_height=512,
        origin_x=1,
        origin_y=2,
        end_x=3,
        end_y=4,
        detected_text="LOGIQ",
        confidence=0.9,
        reason="test",
    )
    db.insert_output("job-1", "study-1", output_resource_id="masked-1")

    counts = db.clear_job_history()

    assert counts["mask_jobs"] == 1
    assert counts["mask_detections"] == 1
    assert counts["mask_outputs"] == 1
    assert counts["mask_audit_events"] >= 1
    assert db.get_all_jobs() == []
    assert db.get_job_detections("job-1") == []
    assert db.get_job_outputs("job-1") == []
    assert db.get_audit_events("job-1") == []
