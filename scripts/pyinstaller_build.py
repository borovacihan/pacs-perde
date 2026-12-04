"""Build a frozen PACS Perde Windows bundle or the offline CPU installer."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from importlib.metadata import packages_distributions
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

from prepare_ocr_models import has_expected_hash, prepare_ocr_models


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_DIST = ROOT / "dist" / "windows"
BUILD_DIR = ROOT / "build" / "windows"
NSSM_RELEASE = "nssm-2.24-101-g897c7ad"
NSSM_ARCHIVE_HASH = "99f5045fffbffb745d67fe3a065a953c4a3d9c253b868892d9b685b0ee7d07b8"


def find_inno_setup(explicit_path: Path | None) -> Path:
    if explicit_path:
        if explicit_path.is_file():
            return explicit_path.resolve()
        raise SystemExit(f"Inno Setup compiler not found at {explicit_path}")

    on_path = shutil.which("ISCC.exe")
    if on_path:
        return Path(on_path)
    for base in (os.getenv("LOCALAPPDATA"), os.getenv("ProgramFiles(x86)"), os.getenv("ProgramFiles")):
        if base:
            for folder in ("Programs/Inno Setup 6", "Inno Setup 6"):
                compiler = Path(base, folder, "ISCC.exe")
                if compiler.is_file():
                    return compiler

    raise SystemExit("Install Inno Setup 6.5 or newer, or pass --iscc PATH.")


def check_build_environment(target: str) -> None:
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("Build the Windows installer using 64-bit Python on Windows.")

    import onnxruntime
    import torch

    cuda_target = target == "cuda"
    expected_ort = "onnxruntime-gpu" if cuda_target else "onnxruntime"
    installed_ort = {
        distribution.lower().replace("_", "-")
        for distribution in packages_distributions().get("onnxruntime", [])
    }
    cuda_provider = "CUDAExecutionProvider" in onnxruntime.get_available_providers()
    if installed_ort != {expected_ort} or bool(torch.version.cuda) != cuda_target or cuda_provider != cuda_target:
        raise SystemExit(f"Use a clean {target.upper()} build environment with {expected_ort} and matching PyTorch wheels.")


def prepare_service_wrapper() -> None:
    tools = BUILD_DIR / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    archive = tools / f"{NSSM_RELEASE}.zip"
    if not has_expected_hash(archive, NSSM_ARCHIVE_HASH):
        with urlopen(f"https://nssm.cc/ci/{NSSM_RELEASE}.zip", timeout=120) as download:
            data = download.read()
        if hashlib.sha256(data).hexdigest() != NSSM_ARCHIVE_HASH:
            raise ValueError("NSSM release archive failed SHA-256 verification")
        archive.write_bytes(data)
    with ZipFile(archive) as zipped:
        (tools / "nssm.exe").write_bytes(zipped.read(f"{NSSM_RELEASE}/win64/nssm.exe"))
        (tools / "nssm-README.txt").write_bytes(zipped.read(f"{NSSM_RELEASE}/README.txt"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--installer", action="store_true", help="Also compile the one-file setup executable")
    parser.add_argument("--iscc", type=Path, help="Path to the Inno Setup ISCC.exe compiler")
    parser.add_argument("--version", default="1.0.2", help="Windows setup display version, e.g. 1.0.2")
    parser.add_argument("--model-cache", type=Path, default=Path.home() / ".EasyOCR" / "model")
    args = parser.parse_args()

    if args.installer and args.target != "cpu":
        parser.error("The setup executable must use the offline CPU bundle")
    if re.fullmatch(r"\d+\.\d+\.\d+", args.version) is None:
        parser.error("Use a numeric version such as 1.0.1")

    compiler = find_inno_setup(args.iscc) if args.installer else None
    cuda_manifest = WINDOWS_DIST / "cuda" / "pacs-perde-cuda.json"
    if compiler and cuda_manifest.is_file():
        manifest_version = json.loads(cuda_manifest.read_text(encoding="utf-8"))["version"]
        if manifest_version != f"v{args.version}":
            parser.error(f"The CUDA manifest is for {manifest_version}, expected v{args.version}")
    check_build_environment(args.target)
    target_directory = "cpu" if args.target == "cpu" else "full-cuda"
    models = ROOT / "build" / "ocr-models"
    prepare_ocr_models(models, args.model_cache)
    if compiler:
        prepare_service_wrapper()
    build_env = os.environ.copy()
    build_env.pop("PYTHONHOME", None)
    build_env.pop("PYTHONPATH", None)
    build_env["PACS_BUILD_MODELS"] = str(models)
    build_env["PACS_BUILD_TARGET"] = args.target
    subprocess.run(
        [
            sys.executable, "-E", "-m", "PyInstaller", "--noconfirm",
            "--workpath", str(BUILD_DIR / target_directory),
            "--distpath", str(WINDOWS_DIST / target_directory),
            str(ROOT / "pacs_perde_backend.spec"),
        ],
        check=True,
        cwd=ROOT,
        env=build_env,
    )

    if compiler:
        subprocess.run(
            [str(compiler), "/Qp", f"/DReleaseVersion={args.version}", str(ROOT / "scripts" / "pacs_perde_installer.iss")],
            check=True,
            cwd=ROOT,
        )
        print(WINDOWS_DIST / "installer" / "pacs-perde-setup.exe")


if __name__ == "__main__":
    main()
