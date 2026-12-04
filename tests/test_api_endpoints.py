from hashlib import sha256

from backend.app.main import get_profiles, get_orthanc_studies, get_modalities, register_modality, delete_modality, export_job_outputs, send_job_outputs_to_pacs, get_orthanc_local_info, clear_jobs
from backend.app.storage.models import ModalityRegister, SendToPacsRequest
from unittest.mock import call, patch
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

@pytest.fixture
def validated_bulk_job(monkeypatch, tmp_path):
    from backend.app import main
    from backend.app.storage import db

    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    monkeypatch.setattr(main, "EXPORTS_DIR", tmp_path)
    db.init_db()
    db.create_job_record("job", "review", "research-deid-v1", "bulk-studies",
                         ["approved", "declined", "warning", "legacy", "same-id"])
    validated = b"validated derived data"
    digest = sha256(validated).hexdigest()
    db.insert_output("job", "approved", "derived-study", validated_instances={"derived-instance": digest})
    db.insert_output("job", "declined", status="skipped")
    db.insert_output("job", "warning", "warning-output", status="validation_warning",
                     validated_instances={"warning-instance": digest})
    db.insert_output("job", "legacy", "legacy-output")
    db.insert_output("job", "same-id", "same-id", validated_instances={"same-id": digest})
    db.complete_job_record("job", status="completed")
    (tmp_path / "job_dicom.zip").write_bytes(b"legacy archive carrying raw data")
    return validated


def test_export_job_outputs_contains_only_exact_validated_instance(validated_bulk_job):
    import asyncio
    import io
    import zipfile

    with patch("backend.app.main.OrthancClient") as cls:
        cls.return_value.get_instance_file.return_value = validated_bulk_job
        response = export_job_outputs("job")

    async def read_archive():
        return b"".join([chunk async for chunk in response.body_iterator])

    with zipfile.ZipFile(io.BytesIO(asyncio.run(read_archive()))) as archive:
        assert archive.namelist() == ["derived-instance.dcm"]
        assert archive.read("derived-instance.dcm") == validated_bulk_job
    cls.return_value.get_instance_file.assert_called_once_with("derived-instance")


@pytest.mark.parametrize("modality", ["registered", "dynamic"])
def test_send_job_outputs_only_sends_exact_validated_instance(validated_bulk_job, modality):
    with patch("backend.app.main.OrthancClient") as cls:
        client = cls.return_value
        client.get_instance_file.return_value = validated_bulk_job
        client.store_instance_to_modality.return_value = {"SOPInstanceUID": "1.2.3.4"}
        if modality == "registered":
            name = "PACS_TARGET"
            payload = SendToPacsRequest(modalityName=name)
        else:
            payload = SendToPacsRequest(aet="TEMP_AET", host="192.168.1.200", port=11112)

        response = send_job_outputs_to_pacs("job", payload)

    assert response["orthanc_result"] == {"InstancesSent": 1}
    if modality == "dynamic":
        name = client.register_modality.call_args.args[0]
        assert name.startswith("temp_")
        client.register_modality.assert_called_once_with(name, "TEMP_AET", "192.168.1.200", 11112)
        client.delete_modality.assert_called_once_with(name)
    client.get_instance_file.assert_called_once_with("derived-instance")
    client.store_instance_to_modality.assert_called_once_with(name, validated_bulk_job)


@pytest.mark.parametrize("channel", ["dicom", "jpeg", "pacs"])
def test_egress_refuses_an_instance_replaced_after_validation(validated_bulk_job, channel):
    with patch("backend.app.main.OrthancClient") as cls:
        client = cls.return_value
        client.get_instance_file.return_value = b"replaced with different data under the same ID"
        with pytest.raises(HTTPException) as exc:
            if channel == "pacs":
                send_job_outputs_to_pacs("job", SendToPacsRequest(modalityName="PACS_TARGET"))
            else:
                export_job_outputs("job", channel)

    assert exc.value.status_code == 409
    client.get_instance_file.assert_called_once_with("derived-instance")
    client.store_instance_to_modality.assert_not_called()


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

@pytest.mark.parametrize("archive_format", ["dicom", "jpeg"])
def test_export_rejects_legacy_cache_when_no_output_was_validated(monkeypatch, tmp_path, archive_format):
    from backend.app import main
    from backend.app.storage import db

    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    monkeypatch.setattr(main, "EXPORTS_DIR", tmp_path)
    db.init_db()
    db.create_job_record("job", "review", "research-deid-v1", "bulk-studies", ["approved", "declined"])
    db.insert_output("job", "approved", status="failed")
    db.insert_output("job", "declined", status="success", error_message="No approved regions to mask.")
    db.complete_job_record("job", status="completed")
    (tmp_path / f"job_{archive_format}.zip").write_bytes(b"legacy archive carrying raw data")

    with pytest.raises(HTTPException) as exc:
        export_job_outputs("job", archive_format)
    assert exc.value.status_code == 404


def test_send_to_pacs_rejects_raw_warning_and_unproven_outputs(monkeypatch, tmp_path):
    from backend.app import main
    from backend.app.storage import db

    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    db.init_db()
    db.create_job_record("job", "review", "research-deid-v1", "bulk-studies", ["approved", "declined", "legacy"])
    db.insert_output("job", "approved", output_resource_id="unvalidated", status="validation_warning")
    db.insert_output("job", "declined", status="success", error_message="No approved regions to mask.")
    db.insert_output("job", "legacy", output_resource_id="unproven", status="success")
    db.complete_job_record("job", status="completed")

    with patch.object(main, "OrthancClient") as client:
        with pytest.raises(HTTPException) as exc:
            send_job_outputs_to_pacs("job", SendToPacsRequest(modalityName="PACS_TARGET"))
    assert exc.value.status_code == 400
    client.return_value.store_instance_to_modality.assert_not_called()


def test_send_to_pacs_verifies_every_instance_before_the_first_transfer(validated_bulk_job):
    from backend.app.storage import db

    db.insert_output(
        "job", "approved", "derived-study", validated_instances={
            "first": sha256(validated_bulk_job).hexdigest(),
            "second": sha256(b"original second derived bytes").hexdigest(),
        },
    )
    with patch("backend.app.main.OrthancClient") as cls:
        client = cls.return_value
        client.get_instance_file.side_effect = [validated_bulk_job, b"changed second derived bytes"]
        with pytest.raises(HTTPException) as exc:
            send_job_outputs_to_pacs("job", SendToPacsRequest(modalityName="PACS_TARGET"))

    assert exc.value.status_code == 409
    client.store_instance_to_modality.assert_not_called()


def test_send_to_pacs_reports_partial_transfer_with_the_confirmed_count(validated_bulk_job):
    from backend.app.storage import db

    db.insert_output(
        "job", "approved", "derived-study", validated_instances={
            "a": sha256(validated_bulk_job).hexdigest(),
            "b": sha256(b"second derived bytes").hexdigest(),
        },
    )
    with patch("backend.app.main.OrthancClient") as cls:
        client = cls.return_value
        client.get_instance_file.side_effect = [validated_bulk_job, b"second derived bytes"]
        client.store_instance_to_modality.side_effect = [{"SOPInstanceUID": "1.2.3.4"}, RuntimeError()]
        with pytest.raises(HTTPException) as exc:
            send_job_outputs_to_pacs("job", SendToPacsRequest(modalityName="PACS_TARGET"))

    assert exc.value.status_code == 502
    assert "1 of 2" in exc.value.detail
    assert client.store_instance_to_modality.call_args_list == [
        call("PACS_TARGET", validated_bulk_job), call("PACS_TARGET", b"second derived bytes"),
    ]
