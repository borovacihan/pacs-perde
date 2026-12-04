"""Test real DICOM transfer and pixel masking on a fresh integrated Compose stack."""

from io import BytesIO
import json
from time import monotonic, sleep
from urllib.request import Request, urlopen
from zipfile import ZipFile

from PIL import Image, ImageDraw, ImageFont
from pydicom import dcmread
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid
from pynetdicom import AE
from pynetdicom.sop_class import Verification


ORTHANC = "http://127.0.0.1:8042"
PACS_PERDE = "http://127.0.0.1:8000"


def read(base, path, data=None):
    req = Request(base + path)
    if data is not None:
        req.data = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    with urlopen(req, timeout=35) as response:
        return response.read()


def read_json(base, path, data=None):
    return json.loads(read(base, path, data))


def make_fixture():
    label = Image.new("L", (512, 384))
    font = ImageFont.load_default(size=36)
    ImageDraw.Draw(label).text((30, 13), "TEST PATIENT", font=font, fill=255, stroke_width=1)
    image = label.copy()
    drawing = ImageDraw.Draw(image)
    drawing.ellipse((135, 110, 377, 272), fill=95)
    drawing.ellipse((215, 151, 295, 231), fill=180)

    ds = Dataset()
    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = generate_uid()
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.PatientName = "TEST^PATIENT"
    ds.PatientID = "TEST0001"
    ds.StudyDate = "20260101"
    ds.StudyTime = "120000"
    ds.Modality = "SC"
    ds.ConversionType = "WSD"
    ds.SeriesNumber = ds.InstanceNumber = 1
    ds.Rows, ds.Columns = image.height, image.width
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.PixelRepresentation = 0
    ds.SamplesPerPixel = 1
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.BurnedInAnnotation = "YES"
    ds.PixelData = image.tobytes()
    return ds, label, image


def verification_and_store(ds):
    ae = AE(ae_title="PACS_SMOKE")
    ae.add_requested_context(Verification)
    ae.add_requested_context(SecondaryCaptureImageStorage, ExplicitVRLittleEndian)
    association = ae.associate("127.0.0.1", 4242, ae_title="ORTHANC")
    assert association.is_established, "Local ORTHANC AE rejected a C-STORE association"
    try:
        assert association.send_c_echo().Status == 0
        assert association.send_c_store(ds).Status == 0
    finally:
        association.release()

    # Actual outbound requests originate from the configured Orthanc AE.
    read_json(ORTHANC, "/modalities/pacs-perde/echo", {"Timeout": 10})
    instances = read_json(ORTHANC, "/tools/find", {
        "Level": "Instance", "Query": {"SOPInstanceUID": str(ds.SOPInstanceUID)},
    })
    assert len(instances) == 1
    instance_path = f"/instances/{instances[0]}"
    original = read(ORTHANC, f"{instance_path}/file")
    outgoing = read_json(ORTHANC, "/modalities/pacs-perde/store", {
        "Resources": instances, "Asynchronous": False, "Timeout": 20,
    })
    assert outgoing["RemoteAet"] == "PACS_PERDE" and outgoing["LocalAet"] == "ORTHANC", outgoing
    assert outgoing["InstancesCount"] == 1 and outgoing["FailedInstancesCount"] == 0, outgoing
    assert read(ORTHANC, f"{instance_path}/file") == original
    print("PASS: C-ECHO and C-STORE, local sender -> ORTHANC -> PACS_PERDE -> Orthanc REST", flush=True)
    return instances[0], original


def download_one(job_url, file_format, suffix):
    body = read(PACS_PERDE, f"{job_url}/export?format={file_format}")
    with ZipFile(BytesIO(body)) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith(suffix)]
        assert len(members) == 1, archive.namelist()
        return archive.read(members[0])


def verify_masks(instance, label, source):
    preview = read(PACS_PERDE, f"/pacs-perde/instances/{instance}/preview")
    assert Image.open(BytesIO(preview)).size == source.size
    job_id = read_json(PACS_PERDE, "/pacs-perde/jobs", {
        "resourceType": "instance", "resourceIds": [instance],
        "mode": "auto", "profile": "research-deid-v1",
    })["jobId"]
    job_url = f"/pacs-perde/jobs/{job_id}"
    deadline = monotonic() + 120
    while monotonic() < deadline:
        job = read_json(PACS_PERDE, job_url)
        if job["status"] not in {"queued", "running"}:
            break
        sleep(0.25)
    assert job["status"] == "completed" and job["failedInstances"] == 0, job
    found = read_json(PACS_PERDE, f"{job_url}/review")
    assert found and all(region["detectedText"] is None for region in found), "Expected OCR regions without retained text"

    masked = dcmread(BytesIO(download_one(job_url, "dicom", ".dcm")))
    assert masked.PatientID == str(masked.PatientName) == "ANONYMIZED"
    assert masked.BurnedInAnnotation == "NO"
    assert not masked.file_meta.TransferSyntaxUID.is_compressed
    assert masked.BitsAllocated == 8 and (masked.Columns, masked.Rows) == source.size
    masked_pixels = Image.frombytes("L", source.size, masked.PixelData)
    label_positions = [index for index, value in enumerate(label.tobytes()) if value > 20]
    masked_bytes = masked_pixels.tobytes()
    assert sum(masked_bytes[index] == 0 for index in label_positions) >= 0.99 * len(label_positions)
    center = (180, 145, 333, 236)
    assert masked_pixels.crop(center).tobytes() == source.crop(center).tobytes()

    jpeg = Image.open(BytesIO(download_one(job_url, "jpeg", ".jpg"))).convert("L")
    assert jpeg.size == source.size
    jpeg_bytes = jpeg.tobytes()
    assert sum(jpeg_bytes[index] < 8 for index in label_positions) >= 0.99 * len(label_positions)
    print(f"PASS: {len(found)} OCR regions, mask clears fixture text, DICOM/JPEG decoded", flush=True)


def main():
    system = read_json(ORTHANC, "/system")
    assert system["Name"] == "PACS Perde Integrated Orthanc", "Run against the integrated Compose test stack"
    assert read_json(ORTHANC, "/statistics")["CountInstances"] == 0, "Use an empty disposable Orthanc for this smoke test"
    assert system["DicomAet"] == "ORTHANC" and system["DicomPort"] == 4242, system
    plugin = read_json(ORTHANC, "/plugins/pixels-masker")
    assert "gdcm" in read_json(ORTHANC, "/plugins")
    modality = read_json(ORTHANC, "/modalities?expand")["pacs-perde"]
    assert modality["AET"] == "PACS_PERDE" and modality["Host"] == "172.29.128.12" and modality["Port"] == 11112
    assert read_json(PACS_PERDE, "/health")["orthanc"].startswith("healthy ")
    assert b"PACS Perde" in read(PACS_PERDE, "/dashboard/")
    assert read(PACS_PERDE, "/dashboard/translations.js")
    print(f"PASS: dashboard with Orthanc {system['Version']} and Pixels Masker {plugin['Version']}", flush=True)
    print("PASS: Orthanc configured with PACS_PERDE 172.29.128.12:11112", flush=True)

    ds, label, source = make_fixture()
    instance, original = verification_and_store(ds)
    verify_masks(instance, label, source)
    assert read(ORTHANC, f"/instances/{instance}/file") == original
    print("PASS: source DICOM byte-for-byte unchanged after masking and export", flush=True)


if __name__ == "__main__":
    main()
