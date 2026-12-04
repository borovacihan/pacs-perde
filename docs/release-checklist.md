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
- [ ] Establish the project's release license.
- [x] Publish the setup executable as a single download with installation instructions. [Windows v1.0.1 release](https://github.com/borovacihan/pacs-perde/releases/tag/v1.0.1)
