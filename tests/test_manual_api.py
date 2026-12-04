from fastapi.testclient import TestClient
from backend.app.main import app
from unittest.mock import patch, MagicMock
import pytest

client = TestClient(app, base_url="http://127.0.0.1")

@patch("backend.app.main.db")
def test_add_manual_detection(mock_db):
    # Mock get_job_record to return a valid job
    mock_db.get_job_record.return_value = {
        "id": "job1",
        "status": "review_required",
        "mode": "review",
        "profile": "research-deid-v1",
        "resource_type": "study",
        "resource_ids_json": '["study1"]'
    }
    
    # Mock insert_detection to return a detection ID
    mock_db.insert_detection.return_value = "det1"
    
    # Mock get_detection to return the inserted detection details
    mock_db.get_detection.return_value = {
        "id": "det1",
        "job_id": "job1",
        "instance_id": "inst1",
        "frame_index": 0,
        "image_width": 1024,
        "image_height": 1024,
        "origin_x": 10,
        "origin_y": 20,
        "end_x": 100,
        "end_y": 200,
        "detected_text": None,
        "confidence": 1.0,
        "reason": "manual",
        "approved": 1,
        "applied": 0
    }
    
    payload = {
        "instanceId": "inst1",
        "frameIndex": 0,
        "originX": 10,
        "originY": 20,
        "endX": 100,
        "endY": 200,
        "imageWidth": 1024,
        "imageHeight": 1024
    }
    
    response = client.post("/pacs-perde/jobs/job1/detections/manual", json=payload)
    
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == "det1"
    assert data["reason"] == "manual"
    assert data["approved"] == 1
    
    mock_db.get_job_record.assert_called_once_with("job1")
    mock_db.insert_detection.assert_called_once_with(
        job_id="job1",
        instance_id="inst1",
        frame_index=0,
        image_width=1024,
        image_height=1024,
        origin_x=10,
        origin_y=20,
        end_x=100,
        end_y=200,
        detected_text=None,
        confidence=1.0,
        reason="manual",
        approved=1,
        applied=0
    )
    mock_db.get_detection.assert_called_once_with("det1")

@patch("backend.app.main.db")
def test_delete_manual_detection(mock_db):
    # Mock get_job_record to return a valid job
    mock_db.get_job_record.return_value = {
        "id": "job1",
        "status": "review_required"
    }
    
    # Mock get_detection to return a manual detection
    mock_db.get_detection.return_value = {
        "id": "det1",
        "job_id": "job1",
        "instance_id": "inst1",
        "reason": "manual"
    }
    
    mock_db.delete_detection_record.return_value = True
    
    response = client.delete("/pacs-perde/jobs/job1/detections/det1")
    
    assert response.status_code == 200
    assert response.json()["message"] == "Manual detection det1 deleted successfully."
    
    mock_db.get_job_record.assert_called_once_with("job1")
    mock_db.get_detection.assert_called_once_with("det1")
    mock_db.delete_detection_record.assert_called_once_with("det1", "job1")

@patch("backend.app.main.db")
def test_delete_non_manual_detection_fails(mock_db):
    # Mock get_job_record to return a valid job
    mock_db.get_job_record.return_value = {
        "id": "job1"
    }
    
    # Mock get_detection to return an OCR detection (not manual!)
    mock_db.get_detection.return_value = {
        "id": "det1",
        "job_id": "job1",
        "instance_id": "inst1",
        "reason": "ocr"
    }
    
    response = client.delete("/pacs-perde/jobs/job1/detections/det1")
    
    assert response.status_code == 400
    assert "Only manual operator-drawn masking regions can be deleted" in response.json()["detail"]
