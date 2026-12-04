import io
import json
import logging
import urllib.error
from contextlib import closing
from unittest.mock import Mock

import numpy as np
from fastapi.testclient import TestClient

from backend.app import jobs, main
from backend.app.orthanc_client import OrthancClient
from backend.app.storage import db


MARKER = "SYNTHETIC OCR PRIVACY TEST TEXT"
REVIEW = "/pacs-perde/jobs/demo-job/review"


def add_detection():
    return db.insert_detection("demo-job", "instance-1", 0, 80, 75, 1, 2, 9, 12, MARKER, 0.92, "ocr")


def test_review_keeps_locations_with_no_raw_ocr(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    monkeypatch.setattr(main, "EXPORTS_DIR", tmp_path / "exports")
    with TestClient(main.app, base_url="http://127.0.0.1") as client:
        db.create_job_record("demo-job", "review", "research-deid-v1", "instance", ["instance-1"])
        detection = add_detection()

        assert db.get_detection(detection)["detected_text"] is None
        response = client.get(REVIEW)
        assert response.status_code == 200
        region, = response.json()
        assert region["detectedText"] is None
        assert [region[key] for key in ("originX", "originY", "endX", "endY")] == [1, 2, 9, 12]
        assert region["confidence"] == 0.92 and region["instanceId"] == "instance-1"
        assert response.headers["cache-control"] == "no-store"


def test_upgrade_scrubs_legacy_text_and_audit_without_dropping_geometry(monkeypatch, tmp_path):
    database = tmp_path / "jobs.sqlite"
    monkeypatch.setattr(db, "DATABASE_PATH", database)
    monkeypatch.setattr(main, "EXPORTS_DIR", tmp_path / "exports")
    db.init_db()
    db.create_job_record("demo-job", "review", "research-deid-v1", "instance", ["instance-1"])
    detection = add_detection()
    db.complete_job_record("demo-job", "failed", MARKER)
    db.insert_output("demo-job", "instance-1", status="validation_warning", error_message="Validation warning: " + MARKER)
    db.log_audit_event("demo-job", "validation_warning", "system", "instance-1", {"detail": MARKER, "count": 1})
    with closing(db.get_db_connection()) as conn, conn:
        conn.execute("PRAGMA user_version=0")
        conn.execute("UPDATE mask_detections SET detected_text=? WHERE id=?", (MARKER, detection))
    assert MARKER.encode() in database.read_bytes()

    client = TestClient(main.app, base_url="http://127.0.0.1")
    assert client.get(REVIEW).json()[0]["detectedText"] is None
    with client:
        assert db.get_detection(detection)["detected_text"] is None
        assert db.get_detection(detection)["end_y"] == 12
        assert MARKER not in client.get("/pacs-perde/jobs/demo-job").text
        audit = client.get("/pacs-perde/jobs/demo-job/audit")
        assert MARKER not in audit.text
        assert any(e["eventType"] == "validation_warning" and json.loads(e["payloadJson"])["count"] == 1 for e in audit.json())
        assert MARKER not in db.get_job_outputs("demo-job")[0]["error_message"]
    assert all(MARKER.encode() not in file.read_bytes() for file in tmp_path.glob("jobs.sqlite*"))


def test_preview_error_keeps_diagnostic_without_raw_exception(monkeypatch, caplog):
    orthanc = Mock()
    orthanc.get_instance_preview.side_effect = RuntimeError(MARKER)
    monkeypatch.setattr(main, "OrthancClient", lambda: orthanc)
    client = TestClient(main.app, base_url="http://127.0.0.1")

    with caplog.at_level(logging.ERROR):
        response = client.get("/pacs-perde/instances/instance-1/preview")

    assert response.status_code == 500
    assert "preview" in response.json()["detail"].lower()
    assert "RuntimeError" in caplog.text
    assert MARKER not in response.text + caplog.text


def test_request_validation_does_not_echo_invalid_payload():
    client = TestClient(main.app, base_url="http://127.0.0.1")
    response = client.post("/pacs-perde/jobs", json={"resourceType": "instance", "resourceIds": MARKER})

    assert response.status_code == 422
    assert "resourceIds" in response.text
    assert MARKER not in response.text


def test_validation_audit_records_residual_text_location_without_the_text(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    db.init_db()
    db.create_job_record("demo-job", "auto", "research-deid-v1", "instance", ["instance-1"])
    monkeypatch.setattr(jobs, "read_validated_instance", lambda *_: b"fixture")
    monkeypatch.setattr(jobs, "dcmread", lambda *_: [])
    monkeypatch.setattr(jobs, "render_derived_image", lambda *_: np.zeros((100, 100), dtype=np.uint8))
    monkeypatch.setattr(jobs.reader, "detect_text_adaptive", lambda *_args, **_kwargs: [{
        "text": MARKER,
        "confidence": 0.97,
        "bbox": [(5, 3), (15, 3), (15, 8), (5, 8)],
    }])

    status = jobs.record_validated_output(
        Mock(), "demo-job", "instance-1", "derived-1", {"derived-1": "test-digest"},
        {"zones": {"top_band_ratio": 0.1}}, "system",
    )

    assert status == "validation_failed"
    event, = [event for event in db.get_audit_events("demo-job") if event["event_type"] == status]
    detail = json.loads(event["payload_json"])["detail"]
    assert MARKER not in detail
    assert "derived-1" in detail and "5, 3" in detail and "0.97" in detail


def test_job_failures_keep_category_without_arbitrary_exception_text(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    db.init_db()
    db.create_job_record("demo-job", "auto", "research-deid-v1", "instance", ["instance-1"])
    monkeypatch.setattr(jobs, "load_profile", Mock(side_effect=RuntimeError(MARKER)))

    with caplog.at_level(logging.ERROR):
        jobs.process_job("demo-job")

    job = db.get_job_record("demo-job")
    assert job["status"] == "failed"
    assert "masking job" in job["error_message"]
    assert "RuntimeError" in caplog.text
    assert MARKER not in job["error_message"] + caplog.text
    assert all(MARKER not in str(event["payload_json"]) for event in db.get_audit_events("demo-job"))


def test_ocr_retry_does_not_log_arbitrary_engine_errors(monkeypatch, caplog):
    reader = jobs.reader
    monkeypatch.setattr(reader.compute, "plan_ocr", lambda *_: reader.compute.OcrPlan(gpu=True))
    monkeypatch.setattr(reader, "get_reader", Mock())
    monkeypatch.setattr(reader, "detect_text", Mock(side_effect=[RuntimeError(MARKER), []]))
    monkeypatch.setattr(reader, "release_gpu_readers", Mock())

    assert reader.detect_text_adaptive(np.zeros((10, 10), dtype=np.uint8), ["en"], allow_gpu=True) == []
    assert "retrying this image on CPU" in caplog.text
    assert MARKER not in caplog.text


def test_orthanc_http_error_retains_status_and_omits_response_body(monkeypatch):
    uri = "http://orthanc.invalid/" + MARKER.replace(" ", "-")
    upstream_error = urllib.error.HTTPError(uri, 503, MARKER, {}, io.BytesIO(MARKER.encode()))
    monkeypatch.setattr("urllib.request.urlopen", Mock(side_effect=upstream_error))
    try:
        OrthancClient().get_system_info()
    except RuntimeError as error:
        assert "503" in str(error)
        assert MARKER not in str(error)
        assert error.__suppress_context__
    else:
        raise AssertionError("Orthanc failure was not reported")
