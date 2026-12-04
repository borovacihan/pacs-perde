# Security policy

Apply application updates before processing studies for sharing. Security fixes are provided for the latest published version. See [GitHub Releases](https://github.com/borovacihan/pacs-perde/releases/latest).

## Report a vulnerability privately

Use [GitHub's private vulnerability reporting form](https://github.com/borovacihan/pacs-perde/security/advisories/new). Include the PACS Perde version, platform, relevant settings with secrets removed, and the smallest set of steps that shows the behavior. Attach synthetic examples only. Keep patient data, credentials, DICOM files from production systems, and identifying screenshots out of reports. Use private reporting for suspected disclosures and the public issue tracker for ordinary bugs.

## Upgrading from earlier versions

Version 1.0.3 adds a checked allowlist for ZIP and PACS output. Create a new job after upgrading to obtain output with this verification. If archives or transfers were made with an earlier version, review the original destination and any retained copies through your organization's established data-handling process.
