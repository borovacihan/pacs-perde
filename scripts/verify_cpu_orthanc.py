"""Exercise real OCR and export on a disposable, local Windows Orthanc."""

import argparse
import io
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch
import zipfile

import cv2
import numpy as np
import pydicom
from pydicom import uid
from pydicom.dataset import FileDataset, FileMetaDataset
from fastapi.testclient import TestClient


WINDOWS_ORTHANC = Path("C:/Program Files/Orthanc Server")
FIXTURES = {
    "CR": (uid.ComputedRadiographyImageStorage, 16),
    "CT": (uid.CTImageStorage, 16),
    "DX": (uid.DigitalXRayImageStorageForPresentation, 16),
    "MG": (uid.DigitalMammographyXRayImageStorageForPresentation, 16),
    "MR": (uid.MRImageStorage, 16),
    "NM": (uid.NuclearMedicineImageStorage, 16),
    "PT": (uid.PositronEmissionTomographyImageStorage, 16),
    "RF": (uid.XRayRadiofluoroscopicImageStorage, 8),
    "SC": (uid.SecondaryCaptureImageStorage, 8),
    "US": (uid.UltrasoundImageStorage, 8),
    "XA": (uid.XRayAngiographicImageStorage, 8),
}


def make_fixture(
    modality, sop_class, bits, *, frames=1, study_uid=None, series_uid=None,
    instance_number=1, bottom=False,
):
    meta = FileMetaDataset()
    meta.TransferSyntaxUID = uid.ExplicitVRLittleEndian
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = uid.generate_uid()
    ds = FileDataset("", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = sop_class
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid or uid.generate_uid()
    ds.SeriesInstanceUID = series_uid or uid.generate_uid()
    ds.PatientName = "TEST^PATIENT"
    ds.PatientID = "TEST0001"
    ds.StudyDescription = "Synthetic fixture"
    ds.StudyDate = "20260101"
    ds.StudyTime = "120000"
    ds.SeriesNumber = 1
    ds.InstanceNumber = instance_number
    ds.Modality = modality
    ds.BurnedInAnnotation = "YES"
    ds.Rows, ds.Columns = 384, 512
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelRepresentation = 0
    ds.BitsAllocated = ds.BitsStored = bits
    ds.HighBit = bits - 1
    if frames > 1:
        ds.NumberOfFrames = frames

    images, label_masks = [], []
    for index in range(frames):
        label = np.zeros((ds.Rows, ds.Columns), np.uint8)
        location = (35, 365) if bottom or index else (35, 42)
        cv2.putText(label, "TEST PATIENT", location, cv2.FONT_HERSHEY_SIMPLEX,
                    1.25, 255, 2, cv2.LINE_AA)
        image = label.copy()
        cv2.ellipse(image, (256, 191), (130, 80), 0, 0, 360, 95, -1)
        cv2.circle(image, (256, 191), 40, 180, -1)
        if bits == 16:
            image = image.astype("<u2") * 16
        images.append(image)
        label_masks.append(label > 20)
    ds.PixelData = np.stack(images).tobytes()
    buffer = io.BytesIO()
    ds.save_as(buffer, enforce_file_format=True)
    return buffer.getvalue(), images, label_masks


def require_ok(response):
    if response.status_code >= 400:
        raise AssertionError(f"{response.request.url.path}: {response.status_code} {response.text}")
    return response


def zip_instances(response):
    with zipfile.ZipFile(io.BytesIO(require_ok(response).content)) as archive:
        return [
            pydicom.dcmread(io.BytesIO(archive.read(member)))
            for member in archive.namelist() if member.lower().endswith(".dcm")
        ]


def wait_for_job(api, job_url):
    deadline = perf_counter() + 90
    while perf_counter() < deadline:
        job = require_ok(api.get(job_url)).json()
        if job["status"] not in {"queued", "running"}:
            return job
        sleep(0.15)
    raise AssertionError(f"Job did not reach a terminal state: {job_url}")


def assert_masks(ds, source, label_mask):
    pixels = ds.pixel_array
    cleared = np.mean(pixels[label_mask] == 0)
    assert cleared >= 0.99, f"Only {cleared:.1%} of known label pixels cleared"
    assert np.array_equal(pixels[144:237, 180:333], source[144:237, 180:333])
    assert str(ds.PatientName) == ds.PatientID == "ANONYMIZED"
    assert ds.BurnedInAnnotation == "NO"
    return cleared


def get_free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def wait_for_orthanc(client, process, expected_name):
    for _ in range(80):
        assert process.poll() is None, "Disposable Orthanc exited during startup"
        try:
            system = client.get_system_info()
        except RuntimeError:
            sleep(0.25)
            continue
        assert system["Name"] == expected_name, "Unexpected Orthanc instance"
        return system
    raise RuntimeError("Disposable Orthanc did not start")


def run_cases(api, client):
    assert require_ok(api.get("/health")).json()["orthanc"].startswith("healthy ")
    job_path = "/pacs-perde/jobs"
    for modality, (sop_class, bits) in FIXTURES.items():
        start = perf_counter()
        raw, images, labels = make_fixture(modality, sop_class, bits)
        instance = client.upload_dicom(raw)["ID"]
        preview = require_ok(api.get(f"/pacs-perde/instances/{instance}/preview"))
        assert preview.content.startswith(b"\x89PNG")
        mode = "review" if modality == "US" else "auto"
        job_id = require_ok(api.post(job_path, json={
            "resourceType": "instance", "resourceIds": [instance],
            "mode": mode, "profile": "research-deid-v1",
        })).json()["jobId"]
        job_url = f"{job_path}/{job_id}"
        job = wait_for_job(api, job_url)
        review = require_ok(api.get(f"{job_url}/review")).json()
        assert review and all(row["frameIndex"] == 0 for row in review), job
        assert all(row["detectedText"] is None for row in review), "OCR text should stay transient"
        if mode == "review":
            assert job["status"] == "review_required"
            require_ok(api.post(f"{job_url}/approve", json={
                "approvals": [{"detectionId": row["id"], "approved": True} for row in review],
            }))
            job = wait_for_job(api, job_url)
        assert job["status"] == "completed" and job["failedInstances"] == 0, job
        exported = zip_instances(api.get(f"{job_url}/export?format=dicom"))
        assert len(exported) == 1 and exported[0].Modality == modality
        cleared = assert_masks(exported[0], images[0], labels[0])
        with zipfile.ZipFile(io.BytesIO(require_ok(api.get(f"{job_url}/export?format=jpeg")).content)) as archive:
            jpg = [member for member in archive.namelist() if member.lower().endswith(".jpg")]
            assert len(jpg) == 1
            pixels = cv2.imdecode(np.frombuffer(archive.read(jpg[0]), np.uint8), cv2.IMREAD_GRAYSCALE)
            assert pixels.shape == labels[0].shape and np.percentile(pixels[labels[0]], 99) < 8
        assert client._request("GET", f"/instances/{instance}/file", is_binary_response=True) == raw
        print(f"{modality} {bits}-bit | {mode} | {len(review)} OCR region(s) | "
              f"{cleared:.1%} label pixels cleared | DICOM/JPEG good | {perf_counter() - start:.2f}s", flush=True)

    study_uid, series_uid = uid.generate_uid(), uid.generate_uid()
    fixtures = {}
    for instance_number, bottom in [(1, False), (2, True)]:
        raw, images, labels = make_fixture(
            "US", *FIXTURES["US"], study_uid=study_uid, series_uid=series_uid,
            instance_number=instance_number, bottom=bottom,
        )
        stored = client.upload_dicom(raw)
        fixtures[instance_number] = (raw, stored["ID"], images[0], labels[0])
    study_job = require_ok(api.post(job_path, json={
        "resourceType": "study", "resourceIds": [stored["ParentStudy"]], "mode": "review",
    })).json()["jobId"]
    study_url = f"{job_path}/{study_job}"
    assert wait_for_job(api, study_url)["status"] == "review_required"
    review = require_ok(api.get(f"{study_url}/review")).json()
    assert len({item["instanceId"] for item in review}) == 2, review
    require_ok(api.post(f"{study_url}/approve", json={
        "approvals": [{"detectionId": row["id"], "approved": True} for row in review],
    }))
    job = wait_for_job(api, study_url)
    assert job["status"] == "completed" and job["failedInstances"] == 0, job
    exported = zip_instances(api.get(f"{study_url}/export?format=dicom"))
    assert len(exported) == 2
    for ds in exported:
        raw, instance, image, label = fixtures[int(ds.InstanceNumber)]
        assert_masks(ds, image, label)
        assert client._request("GET", f"/instances/{instance}/file", is_binary_response=True) == raw
    print("US study review | two same-sized instances with distinct OCR regions | "
          "both DICOM labels cleared and originals retained", flush=True)

    raw, frames, labels = make_fixture("US", uid.UltrasoundMultiFrameImageStorage, 8, frames=2)
    instance = client.upload_dicom(raw)["ID"]
    assert client.get_instance_preview(instance, 0) != client.get_instance_preview(instance, 1)
    direct_result = client.modify_instance(instance, {
        "Force": True,
        "KeepSource": True,
        "MaskPixelData": {"Regions": [{
            "MaskType": "Fill", "FillValue": 0, "RegionType": "2D",
            "Origin": [12, 6], "End": [440, 67],
        }]},
    })
    direct_pixels = pydicom.dcmread(io.BytesIO(direct_result)).pixel_array
    assert np.all(direct_pixels[0][labels[0]] == 0)
    assert np.array_equal(direct_pixels[1][labels[1]], frames[1][labels[1]])
    for mode in ("auto", "review"):
        job_id = require_ok(api.post(job_path, json={
            "resourceType": "instance", "resourceIds": [instance], "mode": mode,
        })).json()["jobId"]
        job_url = f"{job_path}/{job_id}"
        outcome = wait_for_job(api, job_url)
        assert outcome["status"] == "failed" and "multi-frame" in outcome["errorMessage"].lower(), outcome
        for format_name in ("dicom", "jpeg"):
            assert api.get(f"{job_url}/export?format={format_name}").status_code >= 400
    assert client._request("GET", f"/instances/{instance}/file", is_binary_response=True) == raw
    print("US two frames | a fixed first-frame mask leaves the second label intact | "
          "PACS Perde auto/review mask and export blocked", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orthanc-dir", type=Path, default=WINDOWS_ORTHANC)
    args = parser.parse_args()
    executable = (args.orthanc_dir / "Orthanc.exe").resolve(strict=True)
    plugins = [str((args.orthanc_dir / "Plugins" / name).resolve(strict=True))
               for name in ("OrthancGdcm.dll", "OrthancPixelsMasker.dll")]
    port = get_free_port()
    environment = {
        "ORTHANC_URL": f"http://127.0.0.1:{port}", "ORTHANC_USER": "", "ORTHANC_PASSWORD": "",
        "OCR_ENGINE": "easyocr", "CUDA_VISIBLE_DEVICES": "-1", "PACS_COMPUTE_MODE": "cpu",
        "PACS_SHARED_MODE": "false",
        "VIEWPORT_SEGMENTATION_ENGINE": "classic", "LOG_LEVEL": os.getenv("LOG_LEVEL", "WARNING"),
    }
    with TemporaryDirectory(prefix="pacs-perde-orthanc-test-") as directory, patch.dict(os.environ, environment):
        from backend.app import jobs, main as backend
        from backend.app.ocr import reader
        from backend.app.orthanc_client import OrthancClient
        from backend.app.storage import db

        root = Path(directory)
        marker = root.name
        config = root / "orthanc.json"
        config.write_text(json.dumps({
            "Name": marker, "HttpPort": port, "RemoteAccessAllowed": False,
            "AuthenticationEnabled": False, "DicomServerEnabled": False,
            "StorageDirectory": str(root / "orthanc-storage"),
            "IndexDirectory": str(root / "orthanc-index"),
            "Plugins": plugins, "PixelsMasker": {"Enable": True},
        }), encoding="utf-8")
        process = subprocess.Popen(
            [str(executable), f"--logfile={root / 'orthanc.log'}", str(config)],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            client = OrthancClient()
            assert client.base_url == environment["ORTHANC_URL"], "Refusing to use a non-disposable Orthanc URL"
            system = wait_for_orthanc(client, process, marker)
            plugin = client._request("GET", "/plugins/pixels-masker")
            with (
                patch.object(backend, "EXPORTS_DIR", root / "exports"),
                patch.object(jobs, "EXPORTS_DIR", root / "exports"),
                patch.object(db, "DATABASE_PATH", root / "app.db"),
                TestClient(backend.app, base_url="http://127.0.0.1") as api,
            ):
                ocr = reader.get_reader(["en", "tr"], gpu=True)
                assert ocr.device == "cpu", ocr.device
                print(f"Orthanc {system['Version']} | Pixels Masker {plugin['Version']} | "
                      f"EasyOCR device={ocr.device}", flush=True)
                run_cases(api, client)
        except (AssertionError, RuntimeError):
            if process.poll() is not None and (root / "orthanc.log").exists():
                print((root / "orthanc.log").read_text(encoding="utf-8", errors="replace"))
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
