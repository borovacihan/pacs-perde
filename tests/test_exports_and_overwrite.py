from hashlib import sha256
from unittest.mock import patch
import zipfile

import pytest

from backend.app.jobs import pre_generate_exports, cleanup_duplicate_jobs, validated_export_path
from backend.app.main import export_job_outputs, clear_jobs
from backend.app.storage import db
from scripts.verify_cpu_orthanc import FIXTURES, make_fixture


@pytest.fixture
def cache_job(monkeypatch, tmp_path):
    from backend.app import jobs, main

    monkeypatch.setattr(jobs, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(main, "EXPORTS_DIR", tmp_path / "exports")
    monkeypatch.setattr(db, "DATABASE_PATH", tmp_path / "jobs.sqlite")
    raw, _, _ = make_fixture("SC", *FIXTURES["SC"])
    manifest = {"derived-instance": sha256(raw).hexdigest()}
    db.init_db()
    db.create_job_record("job", "review", "research-deid-v1", "study", ["approved", "declined"])
    db.insert_output("job", "approved", "derived-study", validated_instances=manifest)
    db.insert_output("job", "declined", status="success", error_message="No approved regions to mask.")
    db.complete_job_record("job", status="completed")
    return raw, manifest, jobs.EXPORTS_DIR


@pytest.mark.parametrize("archive_format", ["dicom", "jpeg"])
def test_pre_generation_publishes_only_closed_archives_of_validated_instances(monkeypatch, cache_job, archive_format):
    from backend.app import jobs

    raw, manifest, exports = cache_job
    destination = validated_export_path(exports, "job", archive_format, manifest)
    visible_during_write = []

    class Client:
        def get_instance_file(self, instance_id):
            assert instance_id == "derived-instance"
            visible_during_write.append(destination.exists())
            return raw

    monkeypatch.setattr(jobs, "OrthancClient", Client)
    pre_generate_exports("job")

    assert visible_during_write == [False, archive_format == "dicom"]
    assert destination.is_file()
    with zipfile.ZipFile(destination) as archive:
        names = archive.namelist()
        assert len(names) == 1
        if archive_format == "dicom":
            assert archive.read(names[0]) == raw
        else:
            assert archive.read(names[0]).startswith(b"\xff\xd8")
    assert sorted(path.suffix for path in exports.iterdir()) == [".zip", ".zip"]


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

def test_export_job_outputs_serves_only_the_approved_cache(cache_job):
    raw, manifest, exports = cache_job
    with patch("backend.app.jobs.OrthancClient") as cls:
        cls.return_value.get_instance_file.return_value = raw
        pre_generate_exports("job")
    legacy_archive = exports / "job_dicom.zip"
    legacy_archive.write_bytes(b"legacy unverified archive")
    with patch("backend.app.main.OrthancClient") as cls:
        response = export_job_outputs("job")
        cls.assert_not_called()
    assert response.path == str(validated_export_path(exports, "job", "dicom", manifest))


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
