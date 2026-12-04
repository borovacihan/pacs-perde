import os
import shutil
from pathlib import Path
from unittest.mock import patch, MagicMock
import pytest
from backend.app.config import EXPORTS_DIR
from backend.app.jobs import pre_generate_exports, cleanup_duplicate_jobs
from backend.app.main import export_job_outputs, clear_jobs


@pytest.mark.parametrize("archive_type", ["dicom", "jpeg"])
def test_archive_is_visible_only_after_cache_write_finishes(monkeypatch, tmp_path, archive_type):
    from backend.app import jobs

    destination = tmp_path / f"job_{archive_type}.zip"
    visible_during_write = []

    class Client:
        def create_archive(self, resource_ids):
            return b"archive"

        def get_study_instances(self, resource_id):
            return [{"ID": "image"}]

        def get_instance_preview(self, instance_id):
            visible_during_write.append(destination.exists())
            return b"preview"

        def get_instance_tags(self, instance_id):
            return {}

    def observe_file_open(path, mode):
        file = open(path, mode)
        visible_during_write.append(destination.exists())
        return file

    monkeypatch.setattr(jobs, "open", observe_file_open, raising=False)
    monkeypatch.setattr(jobs, "OrthancClient", Client)
    monkeypatch.setattr(jobs, "EXPORTS_DIR", tmp_path)

    if archive_type == "dicom":
        jobs.generate_dicom_zip("job", ["output"])
    else:
        jobs.generate_jpeg_zip("job", ["output"])

    assert visible_during_write == [False]
    assert destination.is_file()
    assert list(tmp_path.iterdir()) == [destination]


@patch("backend.app.jobs.db")
@patch("backend.app.jobs.OrthancClient")
def test_pre_generate_exports(mock_client_class, mock_db, tmp_path):
    # Setup temporary EXPORTS_DIR
    test_exports_dir = tmp_path / "exports"
    test_exports_dir.mkdir()
    
    # Temporarily patch EXPORTS_DIR in jobs
    with patch("backend.app.jobs.EXPORTS_DIR", test_exports_dir):
        mock_db.get_job_outputs.return_value = [
            {"output_resource_id": "out1", "status": "success"},
            {"source_resource_id": "src2", "output_resource_id": None, "status": "success"},
        ]
        
        mock_client = mock_client_class.return_value
        mock_client.create_archive.return_value = b"dicom_zip_data"
        mock_client.get_study_instances.return_value = [{"ID": "inst1", "ParentSeries": "ser1"}]
        mock_client.get_instance_preview.return_value = b"fake_png_data"
        mock_client.get_instance_tags.return_value = {
            "PatientID": "123",
            "PatientName": "TEST_PATIENT",
            "StudyDate": "20260521",
            "StudyDescription": "Brain",
            "SeriesNumber": "1",
            "Modality": "MR",
            "InstanceNumber": "1"
        }
        
        pre_generate_exports("test-job-id")
        
        # Verify files created
        dicom_zip = test_exports_dir / "test-job-id_dicom.zip"
        jpeg_zip = test_exports_dir / "test-job-id_jpeg.zip"
        
        assert dicom_zip.exists()
        assert dicom_zip.read_bytes() == b"dicom_zip_data"
        assert jpeg_zip.exists()

@patch("backend.app.jobs.db")
def test_cleanup_duplicate_jobs(mock_db, tmp_path):
    test_exports_dir = tmp_path / "exports"
    test_exports_dir.mkdir()
    
    # Create mock export files for old and current job
    current_job_id = "job-current"
    old_job_id = "job-old"
    
    (test_exports_dir / f"{current_job_id}_dicom.zip").write_bytes(b"c1")
    (test_exports_dir / f"{current_job_id}_jpeg.zip").write_bytes(b"c2")
    (test_exports_dir / f"{old_job_id}_dicom.zip").write_bytes(b"o1")
    (test_exports_dir / f"{old_job_id}_jpeg.zip").write_bytes(b"o2")
    
    mock_db.get_job_record.return_value = {
        "id": current_job_id,
        "resource_type": "study",
        "resource_ids": ["study_1"]
    }
    
    mock_db.get_all_jobs.return_value = [
        {
            "id": current_job_id,
            "resource_type": "study",
            "resource_ids": ["study_1"]
        },
        {
            "id": old_job_id,
            "resource_type": "study",
            "resource_ids": ["study_1"]
        }
    ]
    
    with patch("backend.app.jobs.EXPORTS_DIR", test_exports_dir):
        cleanup_duplicate_jobs(current_job_id)
        
        # Check old job's files are unlinked
        assert not (test_exports_dir / f"{old_job_id}_dicom.zip").exists()
        assert not (test_exports_dir / f"{old_job_id}_jpeg.zip").exists()
        
        # Current job's files are intact
        assert (test_exports_dir / f"{current_job_id}_dicom.zip").exists()
        assert (test_exports_dir / f"{current_job_id}_jpeg.zip").exists()
        
        # Database delete called
        mock_db.delete_job_records.assert_called_once_with(old_job_id)

@patch("backend.app.main.db")
def test_export_job_outputs_serves_pre_generated(mock_db, tmp_path):
    test_exports_dir = tmp_path / "exports"
    test_exports_dir.mkdir()
    
    job_id = "test-job-3"
    dicom_file = test_exports_dir / f"{job_id}_dicom.zip"
    dicom_file.write_bytes(b"pre_gen_dicom")
    
    with patch("backend.app.main.EXPORTS_DIR", test_exports_dir):
        response = export_job_outputs(job_id, format="dicom")
        assert response is not None
        # FileResponse serves it directly from the path
        assert response.path == str(dicom_file)

@patch("backend.app.main.db")
def test_clear_jobs_purges_files(mock_db, tmp_path):
    test_exports_dir = tmp_path / "exports"
    test_exports_dir.mkdir()
    
    (test_exports_dir / "job1_dicom.zip").write_bytes(b"data1")
    (test_exports_dir / "job2_jpeg.zip").write_bytes(b"data2")
    
    mock_db.clear_job_history.return_value = {"mask_jobs": 2}
    
    with patch("backend.app.main.EXPORTS_DIR", test_exports_dir):
        res = clear_jobs()
        assert res["message"] == "Local masking job queue/history cleared."
        assert not (test_exports_dir / "job1_dicom.zip").exists()
        assert not (test_exports_dir / "job2_jpeg.zip").exists()
