from backend.app.main import get_profiles, get_orthanc_studies, get_modalities, register_modality, delete_modality, export_job_outputs, send_job_outputs_to_pacs, get_orthanc_local_info, clear_jobs
from backend.app.storage.models import ModalityRegister, SendToPacsRequest
from unittest.mock import patch, MagicMock
import pytest
from fastapi import HTTPException

def test_get_profiles():
    profiles = get_profiles()
    assert isinstance(profiles, list)
    assert "research-deid-v1" in profiles

@patch("backend.app.main.db")
def test_clear_jobs(mock_db):
    mock_db.clear_job_history.return_value = {
        "mask_audit_events": 2,
        "mask_outputs": 1,
        "mask_detections": 3,
        "mask_jobs": 1,
    }

    res = clear_jobs()

    assert res["message"] == "Local masking job queue/history cleared."
    assert res["deleted"]["mask_jobs"] == 1
    mock_db.clear_job_history.assert_called_once()

@patch("backend.app.main.OrthancClient")
def test_get_orthanc_studies(mock_client_class):
    mock_client = mock_client_class.return_value
    mock_client.get_studies_expand.return_value = [
        {
            "ID": "study1_uuid",
            "MainDicomTags": {
                "StudyDate": "20260521",
                "StudyDescription": "Brain MRI",
                "StudyInstanceUID": "1.2.3.4"
            },
            "PatientMainDicomTags": {
                "PatientID": "PAT001",
                "PatientName": "JOHN^DOE",
                "PatientBirthDate": "19800101",
                "PatientSex": "M"
            },
            "Series": ["series1", "series2"]
        }
    ]
    
    studies = get_orthanc_studies()
    assert len(studies) == 1
    assert studies[0]["studyId"] == "study1_uuid"
    assert studies[0]["patientName"] == "JOHN^DOE"
    assert studies[0]["seriesCount"] == 2

@patch("backend.app.main.OrthancClient")
def test_get_modalities(mock_client_class):
    mock_client = mock_client_class.return_value
    mock_client.get_modalities_expand.return_value = {
        "PACS_TARGET": {
            "AET": "PACS_AET",
            "Host": "192.168.1.100",
            "Port": 104
        }
    }
    
    modalities = get_modalities()
    assert "PACS_TARGET" in modalities
    assert modalities["PACS_TARGET"]["AET"] == "PACS_AET"

@patch("backend.app.main.OrthancClient")
def test_register_modality(mock_client_class):
    mock_client = mock_client_class.return_value
    mock_client.register_modality.return_value = {}
    
    payload = ModalityRegister(
        aet="PACS_AET",
        host="192.168.1.100",
        port=104
    )
    res = register_modality("PACS_TARGET", payload)
    assert res["message"] == "Modality 'PACS_TARGET' registered successfully."
    mock_client.register_modality.assert_called_once_with("PACS_TARGET", "PACS_AET", "192.168.1.100", 104)

@patch("backend.app.main.OrthancClient")
def test_delete_modality(mock_client_class):
    mock_client = mock_client_class.return_value
    mock_client.delete_modality.return_value = {}
    
    res = delete_modality("PACS_TARGET")
    assert res["message"] == "Modality 'PACS_TARGET' deleted successfully."
    mock_client.delete_modality.assert_called_once_with("PACS_TARGET")

@patch("backend.app.main.db")
@patch("backend.app.main.OrthancClient")
def test_export_job_outputs(mock_client_class, mock_db):
    mock_db.get_job_outputs.return_value = [
        {"output_resource_id": "out1", "status": "success"},
        {"source_resource_id": "src2", "output_resource_id": None, "status": "success"},
        {"output_resource_id": "out3", "status": "validation_warning"}
    ]
    mock_client = mock_client_class.return_value
    mock_client.create_archive.return_value = b"zipbytes"
    
    response = export_job_outputs("test-job")
    assert response is not None
    mock_client.create_archive.assert_called_once_with(["out1", "src2", "out3"])

@patch("backend.app.main.db")
@patch("backend.app.main.OrthancClient")
def test_send_job_outputs_to_pacs(mock_client_class, mock_db):
    mock_db.get_job_outputs.return_value = [
        {"output_resource_id": "out1", "status": "success"},
        {"source_resource_id": "src2", "output_resource_id": None, "status": "success"},
        {"output_resource_id": "out3", "status": "validation_warning"}
    ]
    mock_client = mock_client_class.return_value
    mock_client.store_to_modality.return_value = {"ParentJob": "orthanc-job-id"}
    
    # 1. Registered modality
    payload = SendToPacsRequest(modalityName="PACS_TARGET")
    response = send_job_outputs_to_pacs("test-job", payload)
    assert "Successfully triggered C-STORE" in response["message"]
    mock_client.store_to_modality.assert_called_once_with("PACS_TARGET", ["out1", "src2", "out3"])
    
    # 2. On-the-fly modality
    mock_client.store_to_modality.reset_mock()
    payload = SendToPacsRequest(
        aet="TEMP_AET",
        host="192.168.1.200",
        port=11112
    )
    response = send_job_outputs_to_pacs("test-job", payload)
    mock_client.register_modality.assert_called_once_with("temp_temp_aet", "TEMP_AET", "192.168.1.200", 11112)
    mock_client.store_to_modality.assert_called_once_with("temp_temp_aet", ["out1", "src2", "out3"])

@patch("backend.app.main.OrthancClient")
def test_get_orthanc_local_info(mock_client_class):
    mock_client = mock_client_class.return_value
    mock_client.get_system_info.return_value = {
        "DicomAet": "MY_AET",
        "DicomPort": 5555
    }
    
    res = get_orthanc_local_info()
    assert res["aet"] == "MY_AET"
    assert res["port"] == 5555
    assert "hostname" in res
    assert "ips" in res
    assert isinstance(res["ips"], list)
