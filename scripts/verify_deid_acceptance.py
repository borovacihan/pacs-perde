"""Replay bulk review and inspect synthetic bytes sent to ZIP and a loopback C-STORE SCP.

From the repository root, install the CPU test environment and requirements-dicom.txt,
then run python -m scripts.verify_deid_acceptance --report PATH on Windows with Orthanc installed.
The script starts and cleans up its own Orthanc, SQLite database and export directory.
"""

import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import io
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter, sleep
from unittest.mock import patch
from urllib.parse import urlsplit
import zipfile

import cv2
from fastapi.testclient import TestClient
import numpy as np
import pydicom
from pydicom import Dataset, uid
from pynetdicom import AE, evt

from scripts.verify_cpu_orthanc import (
    FIXTURES, WINDOWS_ORTHANC, get_free_port, make_fixture, require_ok,
    wait_for_job, wait_for_orthanc,
)

LISTENER_AET = "PERDE_QA"
INTEGRATED_ORTHANC_NAME = "PACS Perde Integrated Orthanc"
PHI = {
    "AccessionNumber": "QA-ACCESSION0027",
    "InstitutionName": "QA-HOSPITAL0027",
    "ReferringPhysicianName": "QA^REFERRER0027",
    "PerformingPhysicianName": "QA^PERFORMER0027",
    "OperatorsName": "QA^OPERATOR0027",
    "DeviceSerialNumber": "QA-SERIAL0027",
}
NESTED_PHI = "QA^NESTED0027"
NESTED_PROCEDURE_PHI = "QA-PROCEDURE0027"
ROOT_PRIVATE_PHI = "QA-PRIVATE0027"
NESTED_PRIVATE_PHI = "QA-INNER-PRIVATE0027"
OVERLAY_PHI = "QA-OVERLAY0027"
HEADER_SENTINELS = (
    *PHI.values(), NESTED_PHI, NESTED_PROCEDURE_PHI, ROOT_PRIVATE_PHI, NESTED_PRIVATE_PHI, OVERLAY_PHI,
)


@dataclass
class Fixture:
    raw: bytes
    pixels: np.ndarray
    label: np.ndarray
    instance_id: str
    study_id: str
    dicom: Dataset


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def serialize(ds):
    data = io.BytesIO()
    ds.save_as(data, enforce_file_format=True)
    return data.getvalue()


def enrich_fixture(raw):
    ds = pydicom.dcmread(io.BytesIO(raw))
    for key, value in PHI.items():
        setattr(ds, key, value)
    ds.private_block(0x0011, "PERDE_QA", create=True).add_new(0x01, "LO", ROOT_PRIVATE_PHI)
    request = Dataset()
    request.RequestedProcedureID = NESTED_PROCEDURE_PHI
    request.RequestingPhysician = NESTED_PHI
    request.private_block(0x0011, "PERDE_QA", create=True).add_new(0x01, "LO", NESTED_PRIVATE_PHI)
    ds.RequestAttributesSequence = [request]

    overlay = np.zeros((32, 128), dtype=np.uint8)
    cv2.putText(overlay, "QA NAME", (2, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 1, 1)
    ds.add_new((0x6000, 0x0010), "US", overlay.shape[0])
    ds.add_new((0x6000, 0x0011), "US", overlay.shape[1])
    ds.add_new((0x6000, 0x0022), "LO", OVERLAY_PHI)
    ds.add_new((0x6000, 0x0040), "CS", "G")
    ds.add_new((0x6000, 0x0050), "SS", [80, 220])
    ds.add_new((0x6000, 0x0100), "US", 1)
    ds.add_new((0x6000, 0x0102), "US", 0)
    ds.add_new((0x6000, 0x3000), "OW", np.packbits(overlay, bitorder="little").tobytes())
    return serialize(ds)


def store_fixture(client, *, enriched=False):
    raw, images, labels = make_fixture("SC", *FIXTURES["SC"])
    if enriched:
        raw = enrich_fixture(raw)
    dicom = pydicom.dcmread(io.BytesIO(raw))
    assert np.array_equal(dicom.pixel_array, images[0]) and labels[0].any()
    if enriched:
        assert all(value.encode("ascii") in raw for value in HEADER_SENTINELS)
        assert dicom.overlay_array(0x6000).any()
    response = client.upload_dicom(raw)
    return Fixture(raw, images[0], labels[0], response["ID"], response["ParentStudy"], dicom)


def known_label_region(fixture):
    ys, xs = np.where(fixture.label)
    return (int(xs.min()) - 5, int(ys.min()) - 5, int(xs.max()) + 6, int(ys.max()) + 6)


def covers_label(review, fixture):
    covered = selected_pixels(review, fixture.pixels.shape)
    return bool(covered[fixture.label].all())


def selected_pixels(review, shape):
    selected = np.zeros(shape, dtype=bool)
    for row in review:
        x1, y1, x2, y2 = (int(row[key]) for key in ("originX", "originY", "endX", "endY"))
        selected[y1:y2 + 1, x1:x2 + 1] = True
    return selected


def prepare_review(api, client, *, enriched):
    approved, declined = (store_fixture(client, enriched=enriched) for _ in range(2))
    assert approved.study_id != declined.study_id
    created = require_ok(api.post("/pacs-perde/bulk/studies/mask", json={
        "orthancIds": [approved.study_id, declined.study_id],
        "profile": "research-deid-v1",
        "mode": "review",
    })).json()
    assert created["resourceCount"] == 2, created
    job_url = f"/pacs-perde/jobs/{created['jobId']}"
    job = wait_for_job(api, job_url)
    assert job["status"] == "review_required" and job["totalInstances"] == 2, job
    rows = require_ok(api.get(f"{job_url}/review")).json()
    ocr_counts = {fixture.instance_id: sum(
        row["instanceId"] == fixture.instance_id and
        any(reason in row["reason"] for reason in ("peripheral-zone", "center-zone"))
        for row in rows
    ) for fixture in (approved, declined)}
    manual_count = 0
    for fixture in (approved, declined):
        fixture_rows = [row for row in rows if row["instanceId"] == fixture.instance_id]
        if covers_label(fixture_rows, fixture):
            continue
        x1, y1, x2, y2 = known_label_region(fixture)
        height, width = fixture.pixels.shape
        rows.append(require_ok(api.post(f"{job_url}/detections/manual", json={
            "instanceId": fixture.instance_id, "frameIndex": 0,
            "imageWidth": width, "imageHeight": height,
            "originX": x1, "originY": y1, "endX": x2, "endY": y2,
        })).json())
        manual_count += 1
    decisions = [{"detectionId": row["id"], "approved": row["instanceId"] == approved.instance_id}
                 for row in rows]
    approved_rows = [row for row in rows if row["instanceId"] == approved.instance_id]
    coverage = selected_pixels(approved_rows, approved.pixels.shape)
    assert coverage[approved.label].all()
    return created["jobId"], job_url, approved, declined, decisions, coverage, ocr_counts, manual_count


def inspect_dicom(payload, approved, declined, coverage, *, enriched):
    ds = pydicom.dcmread(io.BytesIO(payload))
    pixels = ds.pixel_array
    known_inputs = {str(fixture.dicom.SOPInstanceUID): decision
                    for fixture, decision in ((approved, "approve"), (declined, "decline"))}
    changed_outside = int(np.count_nonzero((pixels != approved.pixels) & ~coverage))
    output = {
        "sha256": sha256(payload),
        "same_bytes_as_input": any(payload == fixture.raw for fixture in (approved, declined)),
        "same_sop_uid_as_input": str(ds.SOPInstanceUID) in known_inputs,
        "matching_source_decision": known_inputs.get(str(ds.SOPInstanceUID)),
        "same_study_uid_as_input": ds.StudyInstanceUID in {
            approved.dicom.StudyInstanceUID, declined.dicom.StudyInstanceUID,
        },
        "same_series_uid_as_input": ds.SeriesInstanceUID in {
            approved.dicom.SeriesInstanceUID, declined.dicom.SeriesInstanceUID,
        },
        "sop_uid": str(ds.SOPInstanceUID),
        "known_label_pixels": int(approved.label.sum()),
        "known_label_pixels_zeroed": int(np.count_nonzero(pixels[approved.label] == 0)),
        "pixels_changed_outside_approved_regions": changed_outside,
        "patient_fields_anonymized": str(ds.PatientName) == ds.PatientID == "ANONYMIZED",
        "burned_in_annotation": str(ds.get("BurnedInAnnotation", "")),
    }
    if enriched:
        output.update({
            "configured_phi_tags_nonempty": [key for key in PHI if ds.get(key)],
            "remaining_private_tags": [str(element.tag) for element in ds.iterall() if element.tag.is_private],
            "remaining_overlay_tags": [str(element.tag) for element in ds.iterall()
                                       if 0x6000 <= element.tag.group <= 0x601E],
            "remaining_fixture_sentinels": [value for value in HEADER_SENTINELS if value.encode("ascii") in payload],
        })
    return output


def zip_members(api, job_url, format_name):
    response = api.get(f"{job_url}/export?format={format_name}")
    if response.status_code != 200:
        return response.status_code, []
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        file_names = [name for name in archive.namelist() if not name.endswith("/")]
        return response.status_code, [archive.read(name) for name in file_names]


def inspect_jpeg(payload, approved):
    pixels = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_GRAYSCALE)
    assert pixels is not None and pixels.shape == approved.label.shape
    return {"known_label_pixels_p99": float(np.percentile(pixels[approved.label], 99))}


def send_to_listener(api, client, job_url, host, port):
    response = api.post(f"{job_url}/send-to-pacs", json={
        "aet": LISTENER_AET, "host": host, "port": port,
    })
    if response.status_code != 200:
        return response.status_code, None
    store_job = response.json()["orthanc_result"]
    if "InstancesSent" in store_job:
        return response.status_code, {"transport": "synchronous", "instances_sent": store_job["InstancesSent"]}

    # Frozen releases dispatched asynchronous jobs. Wait for delivery when replaying the baseline.
    orthanc_job_id = store_job.get("ID") or store_job.get("ParentJob")
    assert orthanc_job_id, store_job
    deadline = perf_counter() + 30
    while perf_counter() < deadline:
        state = client._request("GET", f"/jobs/{orthanc_job_id}")["State"]
        if state in {"Success", "Failure"}:
            return response.status_code, {"transport": "asynchronous", "job_state": state}
        sleep(0.1)
    raise AssertionError(f"Orthanc C-STORE did not finish: {store_job}")


def evaluate(result, expected_output):
    problems = []
    expected_count = int(expected_output)
    for name in ("dicom_zip", "jpeg_zip", "pacs"):
        channel = result[name]
        if len(channel["instances"]) != expected_count:
            problems.append(f"{name} delivered {len(channel['instances'])}; expected {expected_count}")
        if expected_output and channel["http_status"] != 200:
            problems.append(f"{name} HTTP {channel['http_status']}; expected 200")
        if not expected_output and channel["http_status"] < 400:
            problems.append(f"{name} HTTP {channel['http_status']}; expected rejection")
    confirmation = result["pacs"]["orthanc_confirmation"]
    if expected_output and not (confirmation and (
        confirmation.get("instances_sent") == expected_count or confirmation.get("job_state") == "Success"
    )):
        problems.append(f"Orthanc C-STORE reported {confirmation}")
    elif not expected_output and confirmation is not None:
        problems.append("PACS dispatched C-STORE without a verified output")
    approved, declined = result["source_outcomes"]
    if expected_output and (result["job_status"] != "completed" or approved["status"] != "success"
                            or not approved["output_resource_id"]):
        problems.append("The approved fixture did not produce a successful derivative")
    if declined["status"] != "skipped" or declined["output_resource_id"]:
        problems.append("The declined fixture was not recorded as skipped")
    if not expected_output and result["job_status"] == "completed":
        problems.append("The job reported completion without a verified derivative")
    if not expected_output and result["cached_exports"]:
        problems.append("The job generated cached archives without a verified derivative")
    for name in ("dicom_zip", "pacs"):
        for instance in result[name]["instances"]:
            if (instance["same_bytes_as_input"] or instance["same_sop_uid_as_input"]
                    or instance["same_study_uid_as_input"] or instance["same_series_uid_as_input"]):
                problems.append(f"{name} delivered an original identity")
            if (instance["known_label_pixels_zeroed"] != instance["known_label_pixels"]
                    or instance["pixels_changed_outside_approved_regions"]):
                problems.append(f"{name} did not apply only the expected pixel mask")
            if not instance["patient_fields_anonymized"] or instance["burned_in_annotation"] != "NO":
                problems.append(f"{name} did not de-identify the patient fields and annotation flag")
            for key in ("configured_phi_tags_nonempty", "remaining_private_tags", "remaining_overlay_tags",
                        "remaining_fixture_sentinels"):
                if instance.get(key):
                    problems.append(f"{name} still contains {key}: {instance[key]}")
    for instance in result["jpeg_zip"]["instances"]:
        if instance["known_label_pixels_p99"] >= 8:
            problems.append("jpeg_zip contains the known burned-in label")
    dicom_sops = [item["sop_uid"] for item in result["dicom_zip"]["instances"]]
    pacs_sops = [item["sop_uid"] for item in result["pacs"]["instances"]]
    if sorted(dicom_sops) != sorted(pacs_sops):
        problems.append("DICOM ZIP and PACS delivered different SOP instances")
    if not all(source["orthanc_original_unchanged"] for source in result["sources"]):
        problems.append("A source DICOM changed in Orthanc")
    if result["injection"] is not None and result["injection_calls"] != 1:
        problems.append(f"The {result['injection']} injection had {result['injection_calls']} calls")
    return problems


def run_case(api, client, jobs, db, exports, cstore_host, *, enriched=False, injection=None):
    job_id, job_url, approved, declined, decisions, coverage, ocr_counts, manual_count = prepare_review(
        api, client, enriched=enriched,
    )
    with ExitStack() as stack:
        forced = None
        if injection == "mask_error":
            forced = stack.enter_context(patch.object(jobs, "apply_pixel_masking_to_resource",
                                                     side_effect=RuntimeError("QA mask failure")))
        elif injection == "validation_warning":
            forced = stack.enter_context(patch.object(jobs, "verify_masked_resource",
                                                     return_value=(False, ["QA validation warning"])))
        require_ok(api.post(f"{job_url}/approve", json={"approvals": decisions}))
        outcome = wait_for_job(api, job_url)

    dataset_bytes = []

    def receive(event):
        ds = event.dataset
        ds.file_meta = event.file_meta
        dataset_bytes.append(serialize(ds))
        return 0x0000

    scp = AE(ae_title=LISTENER_AET)
    scp.add_supported_context(uid.SecondaryCaptureImageStorage)
    listener = scp.start_server((cstore_host, 0), block=False, evt_handlers=[(evt.EVT_C_STORE, receive)])
    try:
        dicom_status, dicom_bytes = zip_members(api, job_url, "dicom")
        jpeg_status, jpeg_bytes = zip_members(api, job_url, "jpeg")
        pacs_status, cstore_confirmation = send_to_listener(api, client, job_url, *listener.server_address)
    finally:
        listener.shutdown()

    outputs = {row["source_resource_id"]: row for row in db.get_job_outputs(job_id)}
    result = {
        "job_id": job_id,
        "job_status": outcome["status"],
        "job_error": outcome["errorMessage"],
        "injection": injection,
        "injection_calls": forced.call_count if forced else None,
        "manual_regions": manual_count,
        "sources": [{
            "decision": decision,
            "sop_uid": str(fixture.dicom.SOPInstanceUID),
            "sha256": sha256(fixture.raw),
            "ocr_regions": ocr_counts[fixture.instance_id],
            "orthanc_original_unchanged": client._request(
                "GET", f"/instances/{fixture.instance_id}/file", is_binary_response=True,
            ) == fixture.raw,
        } for fixture, decision in ((approved, "approve"), (declined, "decline"))],
        "source_outcomes": [{
            key: outputs.get(fixture.study_id, {}).get(key)
            for key in ("status", "output_resource_id", "error_message")
        } for fixture in (approved, declined)],
        "cached_exports": sorted(path.name for path in exports.glob(f"{job_id}*")),
        "dicom_zip": {
            "http_status": dicom_status,
            "instances": [inspect_dicom(raw, approved, declined, coverage, enriched=enriched) for raw in dicom_bytes],
        },
        "jpeg_zip": {"http_status": jpeg_status, "instances": [inspect_jpeg(raw, approved) for raw in jpeg_bytes]},
        "pacs": {
            "http_status": pacs_status,
            "orthanc_confirmation": cstore_confirmation,
            "instances": [inspect_dicom(raw, approved, declined, coverage, enriched=enriched) for raw in dataset_bytes],
        },
    }
    result["problems"] = evaluate(result, expected_output=injection is None)
    return result


@contextmanager
def windows_orthanc(directory, root, http_port):
    executable = (directory / "Orthanc.exe").resolve(strict=True)
    plugins = [str((directory / "Plugins" / name).resolve(strict=True))
               for name in ("OrthancGdcm.dll", "OrthancPixelsMasker.dll")]
    dicom_port = get_free_port()
    while dicom_port == http_port:
        dicom_port = get_free_port()
    config = root / "orthanc.json"
    config.write_text(json.dumps({
        "Name": root.name, "HttpPort": http_port, "RemoteAccessAllowed": False,
        "AuthenticationEnabled": False, "DicomServerEnabled": True, "DicomPort": dicom_port,
        "DicomAlwaysAllowStore": False,
        "StorageDirectory": str(root / "orthanc-storage"),
        "IndexDirectory": str(root / "orthanc-index"),
        "Plugins": plugins, "PixelsMasker": {"Enable": True},
    }), encoding="utf-8")
    process = subprocess.Popen(
        [str(executable), f"--logfile={root / 'orthanc.log'}", str(config)],
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    orthanc = parser.add_mutually_exclusive_group()
    orthanc.add_argument("--orthanc-dir", type=Path, default=WINDOWS_ORTHANC)
    orthanc.add_argument("--orthanc-url", help="Loopback port of an empty disposable integrated Compose Orthanc")
    parser.add_argument("--cstore-host", type=IPv4Address, default=IPv4Address("127.0.0.1"),
                        help="Local receiving address reachable by Orthanc, such as the Linux Docker bridge gateway")
    parser.add_argument("--case", action="append", choices=("mixed", "enriched", "mask_error", "validation_warning"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.orthanc_url:
        url = urlsplit(args.orthanc_url)
        if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username is not None
                or url.password is not None
                or url.path not in {"", "/"} or url.query or url.fragment):
            parser.error("--orthanc-url must be a loopback HTTP origin")
        if not (args.cstore_host.is_private and not args.cstore_host.is_unspecified):
            parser.error("--cstore-host must be a local IPv4 interface")
    elif os.name != "nt":
        parser.error("locally launched Orthanc is Windows-only, use --orthanc-url with disposable Compose")
    elif not args.cstore_host.is_loopback:
        parser.error("locally launched Orthanc requires a loopback --cstore-host")

    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="pacs-perde-acceptance-")))
        if args.orthanc_url:
            orthanc_url = args.orthanc_url.rstrip("/")
            process = None
        else:
            http_port = get_free_port()
            orthanc_url = f"http://127.0.0.1:{http_port}"
            process = stack.enter_context(windows_orthanc(args.orthanc_dir, root, http_port))

        stack.enter_context(patch.dict(os.environ, {
            "ORTHANC_URL": orthanc_url, "ORTHANC_USER": "", "ORTHANC_PASSWORD": "",
            "OCR_ENGINE": "easyocr", "CUDA_VISIBLE_DEVICES": "-1", "PACS_COMPUTE_MODE": "cpu",
            "PACS_DATA_DIR": str(root), "PACS_SHARED_MODE": "false",
            "VIEWPORT_SEGMENTATION_ENGINE": "classic", "LOG_LEVEL": os.getenv("LOG_LEVEL", "WARNING"),
        }))
        from backend.app import jobs, main as backend
        from backend.app.ocr import reader
        from backend.app.orthanc_client import OrthancClient
        from backend.app.storage import db

        client = OrthancClient()
        assert client.base_url == orthanc_url, "Refusing an unexpected Orthanc URL"
        if process:
            system = wait_for_orthanc(client, process, root.name)
        else:
            system = client.get_system_info()
            assert system["Name"] == INTEGRATED_ORTHANC_NAME, "Use disposable integrated Compose Orthanc"
        assert client._request("GET", "/statistics")["CountInstances"] == 0, "Use an empty disposable Orthanc"
        plugin = client._request("GET", "/plugins/pixels-masker")
        api = stack.enter_context(TestClient(
            backend.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000),
        ))
        assert require_ok(api.get("/health")).json()["orthanc"].startswith("healthy ")
        ocr = reader.get_reader(["en", "tr"], gpu=True)
        assert ocr.device == "cpu", ocr.device
        report = {"orthanc": system["Version"], "pixels_masker": plugin["Version"], "ocr_device": ocr.device,
                  "cases": {}}
        exports = root / "exports"
        for name in args.case or ("mixed", "enriched", "mask_error", "validation_warning"):
            result = run_case(api, client, jobs, db, exports, str(args.cstore_host), enriched=name == "enriched",
                              injection=name if name in {"mask_error", "validation_warning"} else None)
            report["cases"][name] = result
            counts = [len(result[channel]["instances"]) for channel in ("dicom_zip", "jpeg_zip", "pacs")]
            print(f"{name} | {result['job_status']} | DICOM ZIP/JPEG ZIP/C-STORE: {counts} | "
                  f"{len(result['problems'])} problem(s)", flush=True)
            for problem in result["problems"]:
                print(f"  {problem}", flush=True)
            if args.report:
                args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return int(any(result["problems"] for result in report["cases"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
