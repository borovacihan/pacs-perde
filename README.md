# PACS Perde

PACS Perde helps prepare DICOM images for research and teaching. Orthanc stores the studies, and PACS Perde finds text written into the image. Review suggested masks beside the original, then apply them to a copy. ZIP downloads and PACS transfers include derived files that pass output verification.

**[Download PACS Perde for Windows (.exe)](https://github.com/borovacihan/pacs-perde/releases/latest/download/pacs-perde-setup.exe)**

Developed by **Cihan Borova** at [BRVsoftware](https://brvsoftware.com).

## Choose an installation

| Your setup | Start here |
| --- | --- |
| Windows computer with access to Orthanc | [Install on Windows](#install-on-windows) |
| Docker and a new local Orthanc server | [Run PACS Perde and Orthanc together](#run-pacs-perde-and-orthanc-together) |
| Docker on Linux with an existing Orthanc server | [Connect Docker to an existing Orthanc](#connect-docker-to-an-existing-orthanc) |

## Install on Windows

Setup requires Windows 10 or 11 (64-bit). PACS Perde connects to an existing Orthanc server where your studies are stored. Ask your PACS or IT team for the server address and any sign-in details if Orthanc runs on another computer. Orthanc needs the Pixels Masker add-on to save masked copies.

1. Download [pacs-perde-setup.exe](https://github.com/borovacihan/pacs-perde/releases/latest/download/pacs-perde-setup.exe), then double-click the downloaded file.
2. If Windows asks whether to let the installer make changes, choose **Yes**.
3. Choose **Use Orthanc on this computer** for a local server. For a different server, choose **Use a custom Orthanc server** and enter the connection details from your PACS or IT team. Continue to **Install**.
4. Leave **Open PACS Perde** selected and click **Finish** to open the dashboard in your browser. You can also open **PACS Perde Dashboard** from the Windows Start menu.

To upgrade, close the dashboard and run the new Setup over the existing installation. Setup reuses the current Orthanc settings and job database. For outputs processed before v1.0.3, create a new masking job after upgrading so the new verification can run.

## Run PACS Perde and Orthanc together

With Docker and the Compose plugin installed, run this from the repository directory. The first build downloads the container images and OCR model files. The stack starts PACS Perde and an Orthanc server with Pixels Masker enabled.

```sh
docker compose -f compose.integrated.yaml up -d --build
```

Open [PACS Perde](http://127.0.0.1:8000/dashboard/) to run jobs and [Orthanc Web](http://127.0.0.1:8042/) to browse or upload DICOM files. The published ports are bound to the local computer.

Use `docker compose -f compose.integrated.yaml stop` to stop the stack. The named volumes retain Orthanc studies, PACS Perde jobs, and exports across restarts.

### DICOM connections in the combined stack

The AE title identifies a DICOM application. Use the HTTP addresses above when opening a browser or configuring the Orthanc API.

| DICOM receiver | AE title | Address | Use |
| --- | --- | --- | --- |
| Orthanc archive | `ORTHANC` | `127.0.0.1:4242` | Send DICOM studies from a tool running on the same computer. |
| PACS Perde receiver | `PACS_PERDE` | `pacs-perde-dicom:11112` | Private to the Compose network. Orthanc registers it as `pacs-perde` at `172.29.128.12:11112`. It forwards received DICOM to Orthanc. |

To send a completed job to another PACS, add its AE title, host, and DICOM port under **PACS settings**. The receiving system must accept DICOM transfers from Orthanc.

## Connect Docker to an existing Orthanc

On Linux, this mode runs only PACS Perde and can reach Orthanc on the same host at `http://127.0.0.1:8042` by default. For another server, set `ORTHANC_URL` to its HTTP address in your shell or the repository’s `.env` file. Set `ORTHANC_USER` and `ORTHANC_PASSWORD` if the server requires sign-in. Use an Orthanc server with Pixels Masker enabled.

```sh
docker compose up -d --build
```

Open [the local dashboard](http://127.0.0.1:8000/dashboard/). The default installation is for use on the local computer.

For a shared deployment, follow the [authenticated HTTPS setup](docs/shared-deployment.md).

## Mask your first study

1. Start with a study in Orthanc. If you are using the combined Docker stack, you can upload a DICOM study in Orthanc Web or send it to the `ORTHANC` receiver above.
2. In PACS Perde, open **Find studies**, select the study, and click **Start review job**.
3. When the job shows **Needs review**, choose **Review masks**. Compare the original and masked preview side by side. Select proposed areas, draw any missing masks, and click **Apply selected masks**. PACS Perde keeps the original in Orthanc and saves a derived copy.
4. When the job completes, open **Output options** to download a DICOM or JPEG ZIP, or choose **Send to PACS** to send the verified DICOM output to a configured destination.

### When output is blocked

ZIP downloads and PACS transfers use the same verification rules. A study you decline, a source image, or a derived image that fails a check is excluded. If a job has zero verified files, its output is unavailable. Check the job result, correct any masks that still need attention, and run a new job when needed. The review overlay keeps the detected regions and confidence, while recognized text from the image is used only during processing. [ZIP and PACS verification](docs/export-verification.md)

The preview can show the first frame of a multi-frame image. PACS Perde blocks masking and export for selections that include multi-frame images. Before sharing, inspect the result for patient information the OCR may have missed and check that measurements and orientation marks stay readable.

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

## Advanced setup

**Windows setup details.** The same Setup EXE installs the CPU runtime offline. On supported NVIDIA machines, Setup automatically downloads about 3.2 GB of optional CUDA components and verifies their checksums. CPU operation remains available if the download fails. Rerun Setup online to retry, or pass `/NOAUTOCUDA` to install only the CPU runtime. Machine-wide installations store configuration and job data under `%ProgramData%\PACS-Perde`.

**Combined Docker ports.** If the default host ports are in use, set `PACS_PERDE_PORT`, `PACS_ORTHANC_HTTP_PORT`, or `PACS_ORTHANC_DICOM_PORT` to unused ports before starting the stack. If you change `PACS_DICOM_SUBNET` or `PACS_DICOM_RECEIVER_IP`, use a matching receiver IP in the [Orthanc configuration](config/orthanc.integrated.json).

**NVIDIA acceleration on Linux.** With a compatible driver and the NVIDIA Container Toolkit, use the CUDA overlay for the Docker setup that connects to an existing Orthanc.

```sh
docker compose -f compose.yaml -f compose.cuda.yaml up -d --build
```

**From source.** Use Python 3.11 and [uv](https://docs.astral.sh/uv/). The application defaults to Orthanc at `http://localhost:8042`. Supply `ORTHANC_URL` to connect elsewhere. Set `PACS_ALLOW_MODEL_DOWNLOAD=1` for the first run if you have no local EasyOCR weights.

```sh
uv venv --python 3.11
uv pip install --torch-backend cpu -r requirements-dev.txt
uv run python run_server.py
```

The application reads studies and previews using Orthanc’s REST API. Applying pixel masks requires the Orthanc Pixels Masker plugin.

## Processing and modalities

Set `PACS_COMPUTE_MODE=cpu` for CPU-only work. In `auto` mode the CUDA distribution measures free VRAM before inference, uses smaller batches as free memory falls, and retries on CPU if CUDA inference fails. A CPU-only distribution uses CPU in both modes. Windows and Linux CUDA builds use the CUDA 12.8 dependency set.

PACS Perde processes **single-frame DICOM instances** with a decodable preview. Workflow checks on public, de-identified clinical DICOM covered CR, CT, DX, MG, MR, NM, PT, RF, US, XA, and a Secondary Capture image. The DX, MG, and US samples produced automatic masks. Manual mask checks on the other samples used prepared review jobs. A separate native two-frame nuclear medicine sample exercised preview and the export block. [Clinical DICOM verification](docs/clinical-verification.md)

Controlled tests checked masking of known burned-in text in synthetic images. The verification report also documents US review and MG preview on an existing Orthanc installation. [Synthetic and Orthanc integration verification](docs/verification.md)

Additional downloads exercised single-frame XC, SM, and an RTIMAGE machine QA sample, plus multiframe preview and export limits for OPT, SM, RTDOSE, and SEG. The report also records the behavior of v1.0.1 on non-image objects. [Additional modality verification](docs/additional-modality-verification.md)

Pixel masking requires image pixels. A masking job fails before OCR if its selection includes a non-image DICOM object, such as a radiotherapy plan (RTPLAN), structure set (RTSTRUCT), registration object (REG), or structured report (SR). The failed job produces no DICOM or JPEG export.

## Checks and builds

```sh
uv run python -m pytest tests -p no:cacheprovider -q
```

Set `PACS_COMPUTE_MODE=cpu` when running tests. The [Windows installer workflow](.github/workflows/windows-installer.yml) builds and smoke-tests the CPU and CUDA payloads. For a local setup build, install the CPU build dependencies from the workflow in a fresh virtual environment and run `python scripts/pyinstaller_build.py --target cpu --installer` with Inno Setup 6.7 or newer. This builds a CPU-only Setup if no CUDA release manifest is provided. The build places the setup executable under `dist/windows/installer`.

See [the release checklist](docs/release-checklist.md) for build and verification status. For suspected unintended disclosure or other security issues, see the [security policy](SECURITY.md).

## License

PACS Perde is available under the [MIT License](LICENSE). The Windows distribution includes the notices for its bundled third-party components.
