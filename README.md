# PACS Perde

PACS Perde prepares DICOM images for research and teaching and is being prepared for free distribution. It connects to Orthanc, uses OCR to find text written into image pixels, and shows proposed masks beside each original preview. Reviewers can select mask areas or draw their own before applying the job.

Developed by **Cihan Borova** at [BRVsoftware](https://brvsoftware.com).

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

## Getting started

**Windows.** Once published, the [latest GitHub release](https://github.com/borovacihan/pacs-perde/releases/latest) provides one Setup EXE. Setup installs the CPU runtime offline. On supported NVIDIA machines, Setup also downloads optional CUDA components and verifies their checksums. CPU operation remains available if the download fails. Rerun Setup with an internet connection to retry, or pass `/NOAUTOCUDA` to install only the CPU runtime. Enter your Orthanc server URL during Setup, then open the PACS Perde shortcut. Machine-wide installations store new configuration and job data under `%ProgramData%\PACS-Perde`.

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

PACS Perde processes **single-frame DICOM instances** with a decodable preview. Controlled tests covered CR, CT, DX, MG, MR, NM, PT, RF, SC, US, and XA from preview through DICOM masking and JPEG export. Checks on an existing Orthanc installation covered US review and MG preview. Multi-frame objects can be previewed at their first frame. Masking and exporting those objects require support for all frames.

See [the verification report](docs/verification.md) for the distinction between controlled fixtures and existing Orthanc data.

Review OCR proposals before export. Visual review checks the placement of selected masks and whether measurements and orientation marks stay readable.

## Checks and builds

```sh
uv run python -m pytest tests -p no:cacheprovider -q
```

Set `PACS_COMPUTE_MODE=cpu` when running tests. The [Windows installer workflow](.github/workflows/windows-installer.yml) builds and smoke-tests the CPU and CUDA payloads. For a local setup build, install the CPU build dependencies from the workflow in a fresh virtual environment and run `python scripts/pyinstaller_build.py --target cpu --installer` with Inno Setup 6.7 or newer. The build places the setup executable under `dist/windows/installer`.

See [the release checklist](docs/release-checklist.md) for build and verification status.
