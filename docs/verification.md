# CPU verification and DICOM modality coverage

Run on Windows with Orthanc 1.12.11, GDCM, Pixels Masker 0.1.1, and EasyOCR. The tests used CPU mode.

## Existing Orthanc data

Read-only checks exercised the existing local Orthanc. The app's health endpoint returned HTTP 200. Review ran with a temporary app database and a client restricted to HTTP GET against Orthanc.

| DICOM modality | Existing Orthanc inventory | Observed on CPU |
| --- | --- | --- |
| US (ultrasound) | Existing US instances | PNG preview and an app review job on a single-frame instance returned three candidate regions using the fast profile with expensive fallback disabled. A second single-frame preview ran through the research-profile detector and returned zero candidate regions. A 164-frame instance returned distinct first and second frame previews from Orthanc. |
| MG (mammography and tomosynthesis) | Existing multiframe MG instances | Orthanc supplied distinct first and second frame previews for a 66-frame instance. A separate 60-frame instance's 2457 × 1890 pixel first-frame preview was resized to 1500 × 1154 pixels for a direct EasyOCR check, which returned zero boxes. This is a preview and diagnostic OCR check. |

No patient identifiers, pixel data, or OCR text from the existing database are included in these results. Orthanc's study, series, instance and storage-size totals matched before and after the checks. Counts of candidate regions describe the OCR response. Ground-truth labels for these images were unavailable.

## Disposable Orthanc and synthetic data

The integration script starts a separate Orthanc process on a loopback port, uploads generated fixtures to its temporary storage, checks the app with real OCR, and then removes the test environment. The fixtures use single-frame 384 × 512 grayscale pixels, Explicit VR Little Endian, a known text label, and a central pattern for detecting unintended masking. Modality names here identify the generated DICOM storage cases.

| Modality | Synthetic DICOM storage tested | Masking mode |
| --- | --- | --- |
| CR | Computed Radiography, 16-bit | Auto |
| CT | CT, 16-bit | Auto |
| DX | Digital X-Ray Presentation, 16-bit | Auto |
| MG | Digital Mammography Presentation, 16-bit | Auto |
| MR | MR, 16-bit | Auto |
| NM | Nuclear Medicine, 16-bit | Auto |
| PT | PET, 16-bit | Auto |
| RF | X-Ray Radiofluoroscopy, 8-bit | Auto |
| SC | Secondary Capture, 8-bit | Auto |
| US | Ultrasound, 8-bit | Review and approval |
| XA | X-Ray Angiography, 8-bit | Auto |

All eleven single-frame fixtures passed on 4 December 2026. Each produced an Orthanc PNG preview, a persisted OCR region, a DICOM ZIP with anonymized metadata, and a JPEG ZIP with the label area suppressed. The tests observed 100% of the known DICOM label pixels filled, unchanged central pixels, and byte-for-byte preserved source DICOM. The study-level review cleared the labels on two same-sized ultrasound instances with text in different positions.

The current review UI and automatic OCR work at frame index 0. The regression suite covers rejection of a selection containing a multiframe member in auto mode, review mode, and approval of a review saved on an earlier version. The integration script also checks a two-frame ultrasound fixture with text in a different position on each frame. It checks direct plugin masking of the first label and preservation of the second label, followed by the app blocking creation of masked archives. Previously generated archives predate this check and retain their original verification status.

Clinical OCR recall requires representative ground truth. Compression variants, color images, presentation states, DICOM video, and clinical labels across device vendors need separate coverage. The research profile's post-mask OCR samples instances within a series and can miss text or other identifiers.

## Reproducing the checks

Use the project Python environment with its dependencies and EasyOCR model weights already available. Remove incompatible inherited Python environment variables if the host sets them.

```powershell
Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
$env:PACS_COMPUTE_MODE = "cpu"
$env:CUDA_VISIBLE_DEVICES = "-1"
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests
.\.venv\Scripts\python.exe -m scripts.verify_cpu_orthanc
```

The integration script expects the Windows Orthanc distribution with `OrthancGdcm.dll` and `OrthancPixelsMasker.dll`. Pass `--orthanc-dir` if it is installed outside the default Windows location. The script checks the identity of its own temporary Orthanc before uploading fixtures and confirms the EasyOCR reader device is `cpu`.

To inspect the existing local inventory without printing resource identifiers, group the series response by modality.

```powershell
$series = Invoke-RestMethod "http://127.0.0.1:8042/series?expand"
$series | Group-Object { $_.MainDicomTags.Modality } | Select-Object Name, Count
```

## Automated test audit

- The CPU suite passed 70 tests on 4 December 2026. The mocked export test emitted one duplicate ZIP entry warning because the fixture gives both resources the same JPEG member path.
- The tests cover OCR normalization, matching, coordinate conversion, per-instance regions, viewport protection, job resolution and review, archiving, and the FastAPI contract. GPU availability, VRAM pressure, GPU failure recovery, and the ONNX segmentation session are simulated in the unit tests.
- The disposable Orthanc check exercises real EasyOCR and the real Pixels Masker. Network DICOM C-STORE is covered with a mocked Orthanc client in the API suite. Clinical distribution, physical GPU execution, and deployment tests require separate verification.
- A separate RapidOCR smoke check returned two boxes on one synthetic ultrasound fixture. Its detector, classifier, and recognizer each reported only `CPUExecutionProvider`.
- Concurrent requests could read a cached archive while the worker was writing it. The cache now publishes each ZIP after it closes. A test observes both DICOM and JPEG paths during writing.

## Distribution checks

- Inno Setup successfully produced one 3,040,933,254-byte Windows setup executable with the CUDA runtime. The frozen backend served the dashboard and translation assets and completed a CPU OCR review against a synthetic Orthanc API. A clean Windows service installation and physical CUDA inference remain pending.
- The Ubuntu CPU Compose test served the dashboard and translation assets and loaded the three-language EasyOCR reader under the unprivileged container user. The same run passed the Windows and Ubuntu pytest jobs. [GitHub Actions results](https://github.com/borovacihan/pacs-perde/actions/runs/47315243275)
