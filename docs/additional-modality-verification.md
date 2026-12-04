# Additional DICOM modality verification

On 4 December 2026, we downloaded and tested 12 DICOM objects from 10 additional modality tags against the PACS Perde v1.0.1 application code. The tests used disposable Orthanc 1.12.11 with Pixels Masker 0.1.1 and EasyOCR on CPU. SHA-256 checks confirmed that each downloaded DICOM was byte-for-byte identical to its source object in temporary Orthanc after the tests. The preceding 11 single-frame categories are covered in the [public clinical verification report](clinical-verification.md).

## Single-frame workflows

Each case produced a PNG preview, ran OCR, and produced readable DICOM and JPEG output through the automatic workflow. OCR returned zero proposals on these cases. For the pixel change check, a pending review record in the temporary database was used to exercise the application's manual mask, approval, and export endpoints on the original DICOM image. The changed pixels were checked against the manual rectangle.

| Modality | Original test object | Manual DICOM mask result | Source |
| --- | --- | --- | --- |
| XC | 24-megapixel color dermoscopic photograph published as DICOM with JPEG Baseline | 2,304 pixels changed in the 48 × 48 rectangle. Decoded pixels outside the rectangle were unchanged. | [ISIC 2020 Challenge Dataset, DICOM Corrected, CC BY-NC 4.0](https://challenge.isic-archive.com/data/#2020) |
| SM | Uncompressed 175 × 265 RGB pathology tissue image at a resampled slide level distributed by IDC | 289 pixels changed. Decoded pixels outside the rectangle were unchanged. | [HTAN-OHSU, CC BY 4.0](https://zenodo.org/records/12689951) |
| RTIMAGE | 1,190 × 1,190 electronic portal image acquired for equipment quality assurance | 2,304 pixels changed. | [Pylinac picket-fence machine QA demo](https://pylinac.readthedocs.io/en/release-v3.43/picketfence.html) |

The ISIC object contains clinical dermoscopy acquired as a photograph and encapsulated in DICOM by the dataset publisher. The RTIMAGE result applies to the machine QA sample. The samples and their exports were kept out of the repository.

## Multiframe boundary

The first-frame preview decoded in each case. Both automatic and review jobs failed with the multiframe guard. Both archive endpoints returned HTTP 404.

| Modality | Original test object | Source |
| --- | --- | --- |
| OPT | Two author-published ophthalmic OCT objects, each 496 × 512 with 49 frames. The first two frames were distinct in each object. | [DeepRT study and public data statement](https://www.nature.com/articles/s42256-020-00247-1) · [Authors' sample repository](https://github.com/theislab/DeepRT) |
| SM | JPEG Baseline slide image with 12 tiles. The first two frames were distinct. | [CGCI-BLGSP slide data, CC BY 4.0](https://zenodo.org/records/17381397) |
| RTDOSE | Radiotherapy dose grid with 153 frames. The first two frames were distinct. | [TCIA Vestibular Schwannoma, CC BY 4.0](https://www.cancerimagingarchive.net/collection/vestibular-schwannoma-seg/) |
| SEG | Segmentation object with 12 frames | [TCIA QIBA VolCT, CC BY 4.0](https://www.cancerimagingarchive.net/analysis-result/qiba-volct-1b/) |

## Non-pixel object status defect in v1.0.1

RTPLAN, RTSTRUCT, REG, and SR each returned HTTP 500 for the image preview. In automatic mode each job displayed `completed` with one failed instance. In review mode each showed four proposed masking rectangles even though the object contained no pixel data. Approving all proposals and declining all proposals both reached `completed` in the separate review tests. The DICOM and JPEG archive endpoints returned HTTP 404 throughout these checks.

Sources were [TCIA Vestibular Schwannoma for RTPLAN and RTSTRUCT](https://www.cancerimagingarchive.net/collection/vestibular-schwannoma-seg/), [TCIA CC-Tumor-Heterogeneity for REG](https://www.cancerimagingarchive.net/collection/cc-tumor-heterogeneity/), and [TCIA DICOM LIDC-IDRI nodules for Enhanced SR](https://www.cancerimagingarchive.net/analysis-result/dicom-lidc-idri-nodules/).

## v1.0.2 retest on the same four files

The updated code checks image dimensions before OCR and fixed-zone fallback. Each of the same four non-image objects reached `failed` in both automatic and review mode, produced zero new detections, and returned HTTP 404 for DICOM and JPEG exports. The downloaded bytes matched the byte-for-byte DICOM fetched back from the temporary Orthanc after testing.

| Object | SHA-256 of original bytes |
| --- | --- |
| RTPLAN | `65ee9816ea67dba21b18740273224092463dc56e30521e9c97bbcec19cbe1e6b` |
| RTSTRUCT | `ed9c08e2f1e886eb46e37a571722d4856368fbc8d8df75ee40d3764c4c899285` |
| REG | `acecd10a5e6466249e463bc1522741a4348e14b98bc2aebd46496e358533f013` |
| SR | `b0895e1712fa6faee485f8c235775066d48f5ceec71f7d4e3a391689bd6f837a` |

Previously saved review jobs were also tested with their old proposals approved and declined. Both paths reached `failed` before applying a mask and both archive endpoints returned HTTP 404. Single-frame SM and RTIMAGE controls still completed with valid manual pixel mask changes and both archive formats. Multiframe RTDOSE and SEG still previewed and stopped before export.

## JPEG 2000 color control

A separate NEMA visible-light interchange test file used the `OT` modality tag, Secondary Capture Image Storage, and lossless JPEG 2000 with YBR_RCT color. It passed PNG preview, CPU OCR, and automatic DICOM/JPEG export. Three OCR regions were recorded and 2,158 decoded pixels changed. Its original bytes were also preserved. This control checks an additional transfer syntax within the previously tested Secondary Capture category. [NEMA sample mirror](https://github.com/uavila/dicom-test-files) · [David Clunie's DICOM sample references](https://www.dclunie.com/#Images)
