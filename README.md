# PACS Perde

PACS Perde helps prepare DICOM images for research and teaching. It finds text written into the image and lets you compare suggested masks with the original before applying them to a copy.

**[Download PACS Perde for Windows (.exe, 351 MB)](https://github.com/borovacihan/pacs-perde/releases/download/v1.0.1/pacs-perde-setup.exe)**

Developed by **Cihan Borova** at [BRVsoftware](https://brvsoftware.com).

## Install on Windows

Setup requires Windows 10 or 11 (64-bit). PACS Perde connects to an existing Orthanc server where your studies are stored. Ask your PACS or IT team for the server address and any sign-in details if Orthanc runs on another computer. Orthanc needs the Pixels Masker add-on to save masked copies.

1. Download [pacs-perde-setup.exe](https://github.com/borovacihan/pacs-perde/releases/download/v1.0.1/pacs-perde-setup.exe), then double-click the downloaded file.
2. If Windows asks whether to let the installer make changes, choose **Yes**.
3. Keep the default Orthanc address if Orthanc runs on this computer. For a different server, enter the address from your PACS or IT team. Continue to **Install**.
4. Leave **Open PACS Perde** selected and click **Finish** to open the dashboard in your browser. You can also open **PACS Perde Dashboard** from the Windows Start menu.

## Mask your first study

1. Open **Find studies**, select a study, and click **Start review job**.
2. In **Jobs**, choose **Review masks** if the job says **Needs review**. Compare the original and masked preview side by side. While the job is in review, you can select proposed areas and draw any missing masks.
3. Click **Apply selected masks** to create a masked copy. For a completed job, open **Output options** to download the DICOM or JPEG files.

The preview can show the first frame of a multi-frame image. PACS Perde blocks masking and export for selections that include multi-frame images.

## Screenshots

The screenshots use a local demo with synthetic study identifiers and images.

![The PACS Perde job queue in English](docs/screenshots/jobs.jpg)

![Original and masked previews in the English review workspace](docs/screenshots/mask-review.jpg)

![The PACS Perde user guide in English](docs/screenshots/user-guide.jpg)

## Supported languages

The dashboard and in-app user guide support these languages.

- English
- Türkçe (Turkish)
- Deutsch (German)

## Other installation options

**Windows setup details.** The same Setup EXE installs the CPU runtime offline. On supported NVIDIA machines, Setup automatically downloads optional CUDA components and verifies their checksums. The optional CUDA download for v1.0.1 is about 3.15 GB. CPU operation remains available if the download fails. Rerun Setup online to retry, or pass `/NOAUTOCUDA` to install only the CPU runtime. Machine-wide installations store configuration and job data under `%ProgramData%\PACS-Perde`.

**Linux.** Run this command with Docker and the Compose plugin installed.

```sh
docker compose up -d --build
```

Open [the local dashboard](http://127.0.0.1:8000/dashboard/). Adjust the Orthanc URL or credentials through the Compose environment if your server is elsewhere. With the NVIDIA Container Toolkit installed and a compatible driver, use the CUDA image.

```sh
docker compose -f compose.yaml -f compose.cuda.yaml up -d --build
```

**From source.** Use Python 3.11 and [uv](https://docs.astral.sh/uv/). The application defaults to Orthanc at `http://localhost:8042`. Supply `ORTHANC_URL` to connect elsewhere. Set `PACS_ALLOW_MODEL_DOWNLOAD=1` for the first run if you have no local EasyOCR weights.

```sh
uv venv --python 3.11
uv pip install --torch-backend cpu -r requirements-dev.txt
uv run python run_server.py
```

Keep the dashboard on loopback unless you deploy it behind an access-controlled gateway. The application reads studies and previews using Orthanc's REST API. Applying pixel masks requires the Orthanc Pixels Masker plugin.

## Processing and modalities

Set `PACS_COMPUTE_MODE=cpu` for CPU-only work. In `auto` mode the CUDA distribution measures free VRAM before inference, uses smaller batches as free memory falls, and retries on CPU if CUDA inference fails. A CPU-only distribution uses CPU in both modes. Windows and Linux CUDA builds use the CUDA 12.8 dependency set.

PACS Perde processes **single-frame DICOM instances** with a decodable preview. Workflow checks on public, de-identified clinical DICOM covered CR, CT, DX, MG, MR, NM, PT, RF, US, XA, and a Secondary Capture image. The DX, MG, and US samples produced automatic masks. Manual mask checks on the other samples used prepared review jobs. A separate native two-frame nuclear medicine sample exercised preview and the export block. [Clinical DICOM verification](docs/clinical-verification.md)

Controlled tests checked masking of known burned-in text in synthetic images. The verification report also documents US review and MG preview on an existing Orthanc installation. [Synthetic and Orthanc integration verification](docs/verification.md)

Additional downloads exercised single-frame XC, SM, and an RTIMAGE machine QA sample, plus multiframe preview and export limits for OPT, SM, RTDOSE, and SEG. The report also records a job-status defect observed on non-pixel objects. [Additional modality verification](docs/additional-modality-verification.md)

Review OCR proposals before export. Visual review checks the placement of selected masks and whether measurements and orientation marks stay readable.

## Checks and builds

```sh
uv run python -m pytest tests -p no:cacheprovider -q
```

Set `PACS_COMPUTE_MODE=cpu` when running tests. The [Windows installer workflow](.github/workflows/windows-installer.yml) builds and smoke-tests the CPU and CUDA payloads. For a local setup build, install the CPU build dependencies from the workflow in a fresh virtual environment and run `python scripts/pyinstaller_build.py --target cpu --installer` with Inno Setup 6.7 or newer. This builds a CPU-only Setup if no CUDA release manifest is provided. The build places the setup executable under `dist/windows/installer`.

See [the release checklist](docs/release-checklist.md) for build and verification status.
