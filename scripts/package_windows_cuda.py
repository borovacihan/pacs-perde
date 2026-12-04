"""Create a split ZIP and integrity manifest for the frozen Windows CUDA release."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


PART_LIMIT = 1_500_000_000
MANIFEST_NAME = "pacs-perde-cuda.json"
REQUIRED_FILES = (
    "pacs_perde_backend.exe",
    "_internal/torch/lib/torch_cuda.dll",
    "_internal/onnxruntime/capi/onnxruntime_providers_cuda.dll",
)
EXCLUDED_FILES = {
    "_internal/torch/lib/cusolverMg64_11.dll",
    "_internal/torch/lib/nvperf_host.dll",
}


def build_release(bundle: Path, output: Path, version: str, part_limit: int = PART_LIMIT) -> Path:
    if re.fullmatch(r"v\d+\.\d+\.\d+", version) is None:
        raise ValueError("Release version must be a GitHub tag such as v1.0.1")
    if not 0 < part_limit <= PART_LIMIT:
        raise ValueError(f"Part limit must be between 1 and {PART_LIMIT} bytes")
    for filename in REQUIRED_FILES:
        if not (bundle / filename).is_file():
            raise FileNotFoundError(f"Missing CUDA bundle file: {filename}")

    manifest = output / MANIFEST_NAME
    if manifest.exists() or any(output.glob("pacs-perde-cuda.part*")):
        raise FileExistsError(f"Release assets already exist in {output}. Use a new output directory.")
    output.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix=".cuda-release-", dir=output) as temporary:
        staging = Path(temporary)
        archive_path = staging / "pacs-perde-cuda.zip"
        files = [
            bundle / "pacs_perde_backend.exe",
            *sorted((bundle / "_internal").rglob("*")),
        ]
        with ZipFile(archive_path, "w", ZIP_DEFLATED, compresslevel=4) as archive:
            for path in files:
                if path.is_symlink():
                    raise ValueError(f"Unexpected symlink in the CUDA bundle: {path}")
                relative = path.relative_to(bundle).as_posix()
                if path.is_file() and relative not in EXCLUDED_FILES:
                    archive.write(path, relative)

        with ZipFile(archive_path) as archive:
            corrupt_entry = archive.testzip()
            if corrupt_entry is not None:
                raise ValueError(f"Corrupt CUDA archive entry: {corrupt_entry}")
            unpacked_size = sum(entry.file_size for entry in archive.infolist())

        parts = split_archive(archive_path, staging, part_limit)
        staged_manifest = staging / MANIFEST_NAME
        staged_manifest.write_text(
            json.dumps({"version": version, "unpacked_size": unpacked_size, "parts": parts}, indent=2) + "\n",
            encoding="utf-8",
        )
        for part in parts:
            (staging / part["name"]).replace(output / part["name"])
        staged_manifest.replace(manifest)
    return manifest


def split_archive(archive_path: Path, staging: Path, part_limit: int) -> list[dict]:
    parts = []
    archive_size = archive_path.stat().st_size
    if archive_size > 99 * part_limit:
        raise ValueError("The CUDA archive does not fit in 99 parts")

    with archive_path.open("rb") as archive:
        while archive_size:
            name = f"pacs-perde-cuda.part{len(parts) + 1:02d}"
            size = min(archive_size, part_limit)
            remaining = size
            checksum = hashlib.sha256()
            with (staging / name).open("wb") as part:
                while remaining:
                    block = archive.read(min(remaining, 8 * 1024 * 1024))
                    if not block:
                        raise EOFError("Unexpected end of the CUDA archive")
                    part.write(block)
                    checksum.update(block)
                    remaining -= len(block)
            parts.append({"name": name, "size": size, "sha256": checksum.hexdigest()})
            archive_size -= size
            print(f"{name} {size} bytes {checksum.hexdigest()}", flush=True)
    return parts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True, help="GitHub release tag, e.g. v1.0.1")
    parser.add_argument("--bundle", type=Path, default=Path("dist/windows/full-cuda/pacs_perde_backend"))
    parser.add_argument("--output", type=Path, default=Path("dist/windows/cuda"))
    options = parser.parse_args()
    print(build_release(options.bundle, options.output, options.version))
