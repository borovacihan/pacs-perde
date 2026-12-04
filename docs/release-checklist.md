# PACS Perde release checklist

Maintained by Cihan Borova at [BRVsoftware](https://brvsoftware.com).

## 1. Establish the baseline

- [x] Run the existing suite with CPU mode and inventory gaps in OCR, API, review, exports, and package tests.
- [x] Confirm the connected Orthanc version and exercise its health, study, and preview endpoints with existing data.
- [x] Identify local DICOM data, job history, credentials, and build artifacts. Keep these out of the public repository.

## 2. Update and verify dependencies

- [x] Record the runtime and build dependencies and verify candidate upgrades against a separate environment.
- [x] Check dependency compatibility and rerun the complete CPU suite. The CUDA 12.8 release uses a separate compatible Torch and ONNX Runtime set.

## 3. Adapt compute use to the host

- [x] Add a CPU override that bypasses GPU discovery and keeps OCR and viewport segmentation on CPU.
- [x] Detect usable NVIDIA CUDA support and recheck free VRAM before inference. Scale recognition batches with available space and send work to CPU when capacity falls.
- [x] On a recoverable GPU failure, release owned GPU resources and finish the affected image on CPU. Cover increasing and decreasing free VRAM and failures in CPU-run tests.

## 4. Make the dashboard usable in three languages

- [x] Verify English, Türkçe, and Deutsch for navigation, masking, review, notifications, and PACS settings.
- [x] Add an in-app usage guide and credit BRVsoftware and Cihan Borova.
- [x] Document the tested modalities and the current per-instance preview and frame limits.

## 5. Verify integration and distribution

- [x] Run representative Orthanc review jobs with the source images preserved. Distinguish real PACS tests from mocked tests and record output cases separately.
- [x] Verify 11 single-frame workflows and the native multiframe export block on public clinical DICOM. Record automatic and operator-drawn mask results separately. [Clinical verification](clinical-verification.md)
- [x] Verify that the Windows v1.0.1 setup is a single 350,617,297-byte executable with offline CPU support, a default local Orthanc option, and a checked dashboard launch on Finish.
- [x] Verify the split optional CUDA runtime under the GitHub asset size limit and test extraction and CPU-mode startup before activation.
- [x] Run the frozen Windows backend on CPU with the bundled dashboard, models, and a synthetic Orthanc review.
- [x] Verify the published setup, service startup, and dashboard on clean Windows in CPU mode. [Windows installation test](https://github.com/borovacihan/pacs-perde/actions/runs/47320737335/job/145000585058)
- [x] Provide a reproducible Linux setup and validate the CPU and CUDA Compose manifests.
- [x] Start the CPU Compose stack on Ubuntu and verify the dashboard, translations, and bundled OCR weights.
- [x] Confirm the production distribution includes the selected GPU runtime and defaults to automatic compute selection. Keep development and validation runs on CPU.
- [ ] Verify inference and CPU fallback on a physical CUDA device.

## 6. Prepare the GitHub release

- [x] Create the public GitHub repository and verify the public source inventory.
- [x] Verify that the README shows three English screenshots from a synthetic demo and lists the three supported languages separately.
- [x] Prepare bundled-component notices for the installer and optional CUDA download.
- [x] Establish the project's [MIT license](../LICENSE) and include it in the Windows and Docker packages.
- [x] Publish the setup executable as a single download with installation instructions. [Windows v1.0.1 release](https://github.com/borovacihan/pacs-perde/releases/tag/v1.0.1)

## v1.0.2 verification

- **Non-image DICOM.** The same RTPLAN, RTSTRUCT, REG, and SR files were tested in automatic and review mode against disposable Orthanc. The Python app and the locally frozen Windows CPU backend both failed all eight jobs before suggesting a mask. Export requests returned HTTP 404, and the original SHA-256 values matched. [Object hashes and results](additional-modality-verification.md#v102-retest-on-the-same-four-files)
- **Turnkey Docker.** Hosted Linux started all three containers and checked Orthanc 1.12.11 with Pixels Masker. The test verified the `PACS_PERDE` AE entry at `172.29.128.12:11112`, real DICOM C-ECHO and C-STORE, a return into Orthanc via its REST API, OCR and pixel masking, decoded DICOM and JPEG output, and preservation of the source bytes. The same run passed the Windows and Linux CPU suites and the existing Linux-container smoke check. [Hosted Docker test log](https://github.com/borovacihan/pacs-perde/actions/runs/47326082991/job/145017469547)
- **Windows Setup.** The hosted build smoke-tested the frozen CPU and CUDA bundles with a mixed image and non-image study and a separate valid OCR review. The compiled installer passed clean Windows service startup, dashboard and translation loading, and default Orthanc and compute config checks. The setup SHA-256 is `68e47614489f3b5c265b5e33b71fbc8e394b1f8d3d19cb5c98cf0256ba414ed8`. [Windows build and installation log](https://github.com/borovacihan/pacs-perde/actions/runs/47325408883/job/145019817933)

The Windows build used commit `527194cba4cb096c62cd69e95662ccb6b14538ca`. The later Docker correction changed only the Compose file and the separate receiver module, which the Windows bundle does not import. The correction and this verification record accompany the release source.

## Windows release checks from v1.0.3

The hosted installer workflow installs the new setup on a clean machine and upgrades a separate v1.0.2 installation with a synthetic job and changed settings. Its logs identify the exact Windows Server image. Record Windows 10 and Windows 11 client results separately when they are available. The hardware smoke test requires the frozen CUDA bundle, a CUDA PyTorch test environment, and an idle 6–8 GiB NVIDIA test adapter.

```powershell
python scripts/smoke_windows_bundle.py --target cuda --physical-gpu
```

The Windows release page provides the SHA-256 of Setup. Verify the downloaded file with `Get-FileHash .\pacs-perde-setup.exe -Algorithm SHA256`. v1.0.3 uses SHA-256 for download verification. A signed release requires a trusted publisher certificate with access to its private key. On an authorized Windows build machine, sign the finished installer before calculating its release hash.

```powershell
./scripts/sign_windows_setup.ps1 -Setup dist/windows/installer/pacs-perde-setup.exe -Thumbprint <certificate-thumbprint>
```

With a pre-provisioned signer, the workflow accepts `PACS_WINDOWS_SIGNING_THUMBPRINT`. Set `PACS_WINDOWS_REQUIRE_SIGNING=true` to stop publishing when the trusted signature is missing. The signing script also verifies the RFC 3161 timestamp. [Microsoft SignTool documentation](https://learn.microsoft.com/en-us/windows/win32/seccrypto/signtool)
