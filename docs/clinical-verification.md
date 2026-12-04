# Public clinical DICOM verification

On 4 December 2026, PACS Perde passed the single-frame workflow checks on 11 public, de-identified clinical DICOM objects in disposable Windows Orthanc 1.12.11 instances with Pixels Masker 0.1.1 and EasyOCR on CPU. This covered ten DICOM modality tag values and one Secondary Capture storage object. A separate native two-frame nuclear medicine object exercised the multiframe safety check.

The samples came from the open CC BY portions of The Cancer Imaging Archive (TCIA) through its public NBIA API. All 12 files carried `PatientIdentityRemoved=YES`. The tests used unchanged DICOM files as distributed by TCIA and ran entirely against temporary Orthanc servers. [TCIA de-identification process](https://www.cancerimagingarchive.net/about-the-cancer-imaging-archive-tcia/) · [TCIA data usage policy](https://www.cancerimagingarchive.net/data-usage-policies-and-restrictions/) · [NBIA public API](https://wiki.cancerimagingarchive.net/display/Public/NBIA%2BSearch%2BREST%2BAPI%2BGuide)

## Single-frame results

Every case produced an Orthanc PNG preview, completed real EasyOCR inference at the original image resolution, and exported DICOM and JPEG ZIPs through the normal automatic job. The DICOM exports had the expected replacement patient fields and the original modality and dimensions. Every JPEG was decoded and checked against the source dimensions. SHA-256 checks confirmed that the downloaded original and the source object in the temporary Orthanc were byte-for-byte equal after processing.

| Clinical DICOM case | Rows × columns | OCR regions | Pixel masking observed | TCIA dataset and license |
| --- | ---: | ---: | --- | --- |
| CR, computed radiography | 2140 × 1760 | 0 | Manual test rectangle, 2,304 pixels changed | [LIDC-IDRI, CC BY 3.0](https://doi.org/10.7937/K9/TCIA.2015.LO9QL9SX) |
| CT, computed tomography | 512 × 512 | 0 | Manual test rectangle, 2,285 pixels changed | [LIDC-IDRI, CC BY 3.0](https://doi.org/10.7937/K9/TCIA.2015.LO9QL9SX) |
| DX, digital radiography for presentation | 2022 × 1556 | 1 | Automatic mask, 10,742 pixels changed | [LIDC-IDRI, CC BY 3.0](https://doi.org/10.7937/K9/TCIA.2015.LO9QL9SX) |
| MG, digital mammography for presentation | 2457 × 1996 | 2 | Automatic masks, 7,061 pixels changed | [CMB-BRCA, CC BY 4.0](https://doi.org/10.7937/dx22-8j71) |
| MR, magnetic resonance | 320 × 230 | 0 | Manual test rectangle, 529 pixels changed | [QIN-SARCOMA, CC BY 4.0](https://doi.org/10.7937/K9/TCIA.2016.fXL9sESs) |
| NM, nuclear medicine | 239 × 128 | 0 | Manual test rectangle, 256 pixels changed | [ACRIN-NSCLC-FDG-PET, CC BY 3.0](https://doi.org/10.7937/tcia.2019.30ilqfcl) |
| PT, positron emission tomography | 200 × 200 | 0 | Manual test rectangle, 400 pixels changed | [LUNG-PET-CT-DX, CC BY 4.0](https://doi.org/10.7937/TCIA.2020.NNC2-0461) |
| RF, X-ray radiofluoroscopy | 1024 × 1024 | 0 | Manual test rectangle, 2,304 pixels changed | [CMB-PCA, CC BY 4.0](https://doi.org/10.7937/25t7-6y12) |
| Secondary Capture Image Storage, with Modality `OT` | 920 × 764 | 0 | Manual test rectangle, 1,625 pixels changed | [TCGA-COAD, CC BY 3.0](https://doi.org/10.7937/K9/TCIA.2016.HJJHBOXZ) |
| US, ultrasound | 768 × 1024 | 5 | Automatic masks, 13,764 pixels changed | [CMB-BRCA, CC BY 4.0](https://doi.org/10.7937/dx22-8j71) |
| XA, X-ray angiography | 1024 × 1024 | 0 | Manual test rectangle, 2,304 pixels changed | [CMB-MML, CC BY 4.0](https://doi.org/10.7937/szkb-sw39) |

For the eight zero-candidate cases, the ordinary automatic export preserved raw pixels. The harness then created a pending review record in its temporary app database on the same source object and exercised the real manual-region, approval, DICOM export, and JPEG export endpoints. Each manual test used an arbitrary measurable rectangle. The DICOM pixels filled with zero inside the test region, pixels outside the mask were unchanged, and the JPEG changed in the corresponding area. The manual check starts from a pending review record.

## Multiframe safety

A separate 1024 × 256 nuclear medicine object carried two native frames. Orthanc returned distinct frame previews. PACS Perde rejected both automatic and review jobs and returned no DICOM or JPEG export. The source passed the same byte-preservation check. [CMB-PCA, CC BY 4.0](https://doi.org/10.7937/25t7-6y12)

## Interpretation

The CPU test used the fast profile with the expensive OCR fallback disabled. The single-frame files used uncompressed Implicit or Explicit VR Little Endian. The cases verify workflow behavior for those specific objects. Clinical OCR recall and completeness of de-identification require separate testing against ground truth. The samples were already de-identified and ground-truth identifiers were unavailable. See the [synthetic verification report](verification.md) for tests with known burned-in text.

## Dataset attribution

All listed datasets were accessed through The Cancer Imaging Archive.

- Armato III, McLennan, et al. (2015), *Data From LIDC-IDRI*. We acknowledge NCI and the Foundation for the National Institutes of Health for their role in creating the LIDC/IDRI database. [Dataset citation](https://doi.org/10.7937/K9/TCIA.2015.LO9QL9SX)
- Huang et al. (2016), *QIN-SARCOMA*. We acknowledge grant U01 CA154602, PI Wei Huang, for supporting collection and sharing. [Dataset citation](https://doi.org/10.7937/K9/TCIA.2016.fXL9sESs)
- Kinahan et al. (2019), *Data from the ACRIN 6668 Trial NSCLC-FDG-PET*, version 2. [Dataset citation](https://doi.org/10.7937/tcia.2019.30ilqfcl)
- Li et al. (2020), *A Large-Scale CT and PET/CT Dataset for Lung Cancer Diagnosis*. [Dataset citation](https://doi.org/10.7937/TCIA.2020.NNC2-0461)
- *Radiology Data from The Cancer Genome Atlas Colon Adenocarcinoma (TCGA-COAD) Collection* (2016). [Dataset citation](https://doi.org/10.7937/K9/TCIA.2016.HJJHBOXZ)
- Data used for the breast carcinoma, prostate cancer and multiple myeloma cases were generated by the National Cancer Institute's Cancer Moonshot Biobank. [CMB-BRCA, version 6](https://doi.org/10.7937/dx22-8j71) · [CMB-PCA, version 12](https://doi.org/10.7937/25t7-6y12) · [CMB-MML, version 11](https://doi.org/10.7937/szkb-sw39)
