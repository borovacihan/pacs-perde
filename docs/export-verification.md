# DICOM export verification

The regression harness submits two one-image Secondary Capture (SC) studies through the bulk review API. It approves the regions in the first study and declines those in the second. Both studies contain the synthetic burned-in text `TEST PATIENT`. The harness reads the actual DICOM and JPEG ZIP entries and runs a DICOM Storage SCP to capture what Orthanc sends. It waits for Orthanc to confirm delivery and verifies that the original instances in Orthanc are still byte-identical.

The enriched case adds six identifying header fields, nested request attributes, top-level and nested private tags, and an overlay with rasterized text. The two fault cases raise a masking error or report a failed validation after masking. They must deliver no instances and must leave no cached archives. The approved derivative in each successful case must have fresh Study, Series and SOP Instance UIDs, clear all 3,536 known label pixels, and preserve the pixels outside the approved region exactly. The enriched derivative must also omit the identifying fields, private tags, overlay tags and all 11 synthetic header sentinels. The harness checks the DICOM contents independently at both destinations.

## Baseline

Orthanc 1.12.11 and Pixels Masker 0.1.1 on Windows, with EasyOCR on CPU, reproduced the issue at commit `0a0bfb1`. The mixed job reported `completed` after failing to resolve the approved derivative. Its DICOM ZIP contained only the declined original, with SHA-256 `69cac0fcf8d9aa22827df7e9b8d6c7d5d80d6bf09351e752e0bf1366b84dc723`. The JPEG still showed the known text. C-STORE also delivered the declined original SOP Instance UID and all 3,536 of its label pixels. The enriched baseline sent all 11 sentinel strings and all eight overlay tags to both DICOM destinations. The mask-error baseline also exported and sent the declined original.

## Result after the export fix

The same Windows setup passed all four cases on 4 December 2026. Each successful C-STORE returned synchronous confirmation of one instance and the receiver recorded one instance.

| Case | Job status | DICOM ZIP | JPEG ZIP | C-STORE received |
| --- | --- | ---: | ---: | ---: |
| First study approved, second declined | `completed` | 1 | 1 | 1 |
| Same review with enriched metadata and overlay | `completed` | 1 | 1 | 1 |
| Injected masking error | `failed` | 0 | 0 | 0 |
| Injected validation failure | `failed` | 0 | 0 | 0 |

In both successful cases, the DICOM ZIP and receiver showed the same derived SOP Instance UID, 3,536 of 3,536 known label pixels cleared, and zero pixel changes outside the approved region. The JPEG had a 99th-percentile value of zero in the known label region. Both DICOM copies from the enriched case had zero remaining identifying header values, private tags, overlay tags, or synthetic sentinel strings. The mask and validation failure cases returned HTTP 404 for both ZIP requests and HTTP 400 for PACS. The original Orthanc instances were byte-identical in all four cases.

The DICOM ZIP member from the successful mixed run had SHA-256 `572c15847a323ae686e60e7783d9cc6efe2928fa230667e8899c092e48f4e227`. The enriched run's DICOM ZIP member had SHA-256 `74c69df64bf967f15b4751e3e6b7e9f242afd6a96c48c592bb9d80a57ff79a89`. The receiver reconstructs the Part 10 file wrapper, so the transport check compares the SOP identity and decoded dataset contents.

## Reproduce

From the repository root, activate a Python 3.11 virtual environment, install the CPU test dependencies, and prepare EasyOCR weights. The report contains synthetic UIDs and SHA-256 digests generated during that run.

```sh
uv pip install --torch-backend cpu -r requirements-dev.txt -r requirements-dicom.txt
python scripts/prepare_ocr_models.py models
```

On Windows with Orthanc, GDCM and Pixels Masker installed, run the following. The script starts and stops a separate Orthanc process and stores its database and files in a temporary directory. Use `--orthanc-dir` if Orthanc is installed outside `C:/Program Files/Orthanc Server`.

```powershell
python -E -m scripts.verify_deid_acceptance --report export-verification.json
```

On a native Linux Docker host, start just the Orthanc service in a disposable integrated Compose project. The runner must be able to bind a Storage SCP to the project's bridge gateway. The harness uses the repository's application with a temporary API database. The Compose project and its storage are removed when the shell exits.

```bash
(
  set -euo pipefail
  qa_project="pacs-perde-export-qa-$$"
  export PACS_ORTHANC_HTTP_PORT=18042 PACS_ORTHANC_DICOM_PORT=14242
  compose=(docker compose -f compose.integrated.yaml -p "$qa_project")
  trap '"${compose[@]}" down --volumes' EXIT
  "${compose[@]}" up -d --wait --wait-timeout 120 orthanc
  gateway=$(docker network inspect "${qa_project}_medical" --format '{{(index .IPAM.Config 0).Gateway}}')
  python -m scripts.verify_deid_acceptance \
    --orthanc-url "http://127.0.0.1:${PACS_ORTHANC_HTTP_PORT}" \
    --cstore-host "$gateway" --report export-verification.json
)
```

The cases use synthetic eight-bit SC images and one research profile. They do not establish that OCR finds all identifying text in arbitrary clinical images.
