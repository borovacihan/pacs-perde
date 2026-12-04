"""Provision the optional Windows CUDA backend during setup."""

import ctypes
import hashlib
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from urllib.request import ProxyHandler, build_opener, urlopen
from zipfile import BadZipFile, ZipFile

import certifi


RELEASE_BASE = "https://github.com/borovacihan/pacs-perde/releases/download"
BLOCK_SIZE = 1024 * 1024
MINIMUM_DRIVER_API = 12080
REQUIRED_FILES = (
    "pacs_perde_backend.exe",
    "_internal/torch/lib/torch_cuda.dll",
    "_internal/onnxruntime/capi/onnxruntime_providers_cuda.dll",
)


def compatible_cuda_device() -> bool:
    if sys.platform != "win32":
        return False
    try:
        driver = ctypes.WinDLL("nvcuda.dll", winmode=0x800)
        version, count = ctypes.c_int(), ctypes.c_int()
        return (
            driver.cuDriverGetVersion(ctypes.byref(version)) == 0
            and version.value >= MINIMUM_DRIVER_API
            and driver.cuInit(0) == 0
            and driver.cuDeviceGetCount(ctypes.byref(count)) == 0
            and count.value > 0
        )
    except (AttributeError, OSError):
        return False


def read_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("Invalid CUDA manifest")
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"v\d+\.\d+\.\d+", version):
        raise ValueError("Invalid CUDA manifest version")
    size = manifest.get("unpacked_size")
    if type(size) is not int or size <= 0:
        raise ValueError("Invalid CUDA expanded size")
    parts = manifest.get("parts")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 99:
        raise ValueError("Invalid CUDA parts list")
    for index, part in enumerate(parts, 1):
        if not isinstance(part, dict) or part.get("name") != f"pacs-perde-cuda.part{index:02}":
            raise ValueError("Invalid CUDA part filename or order")
        if type(part.get("size")) is not int or not 0 < part["size"] < 2**31:
            raise ValueError("Invalid CUDA part size")
        if not isinstance(part.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", part["sha256"]):
            raise ValueError("Invalid CUDA part hash")
    return manifest


def download_archive(path: Path, manifest: dict) -> None:
    base = f"{RELEASE_BASE}/{manifest['version']}"
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    with path.open("wb") as archive:
        for part in manifest["parts"]:
            name = part["name"]
            remaining = part["size"]
            digest = hashlib.sha256()
            print(f"Downloading {name}", flush=True)
            with urlopen(f"{base}/{name}", timeout=30, context=context) as response:
                while remaining:
                    block = response.read(min(BLOCK_SIZE, remaining))
                    if not block:
                        raise ValueError(f"Truncated CUDA download: {name}")
                    digest.update(block)
                    archive.write(block)
                    remaining -= len(block)
                if response.read(1) or digest.hexdigest() != part["sha256"]:
                    raise ValueError(f"CUDA download failed integrity verification: {name}")


def unpack_archive(archive: Path, directory: Path, expected_size: int) -> None:
    paths = set()
    with ZipFile(archive) as source:
        entries = source.infolist()
        if sum(item.file_size for item in entries) != expected_size:
            raise ValueError("Unexpected CUDA archive size")
        for item in entries:
            name = item.filename.removesuffix("/")
            parts = name.split("/")
            if (
                name != REQUIRED_FILES[0] and parts[0] not in {"_internal", "licenses"}
                or any(
                    part in {"", ".", ".."} or part.endswith((" ", "."))
                    or re.search(r'[\\:<>"|?*\x00-\x1f]', part) or PureWindowsPath(part).is_reserved()
                    for part in parts
                )
                or stat.S_ISLNK(item.external_attr >> 16)
                or name.casefold() in paths
            ):
                raise ValueError(f"Unsafe CUDA archive member: {name}")
            paths.add(name.casefold())
            target = directory.joinpath(*parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item) as content, target.open("xb") as output:
                    shutil.copyfileobj(content, output, length=BLOCK_SIZE)
    if not all((directory / name).is_file() for name in REQUIRED_FILES):
        raise ValueError("CUDA archive is missing runtime files")


def probe_windows_backend(bundle: Path) -> None:
    """Check the downloaded binary with a disposable CPU-only process before activation."""
    with TemporaryDirectory(prefix="pacs-cuda-probe-") as temporary:
        state = Path(temporary)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        environment = dict(
            os.environ, PACS_COMPUTE_MODE="cpu", CUDA_VISIBLE_DEVICES="-1",
            PACS_DATA_DIR=temporary, EASYOCR_MODULE_PATH=str(state / "easyocr"),
            PACS_BIND_HOST="127.0.0.1", PACS_PERDE_PORT=str(port),
            ORTHANC_URL="http://127.0.0.1:9", ORTHANC_USER="", ORTHANC_PASSWORD="",
            PYINSTALLER_RESET_ENVIRONMENT="1",
        )
        opener = build_opener(ProxyHandler({}))
        with subprocess.Popen(
            [str(bundle / REQUIRED_FILES[0])], cwd=state, env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as process:
            try:
                deadline = time.monotonic() + 45
                while process.poll() is None and time.monotonic() < deadline:
                    try:
                        with opener.open(f"http://127.0.0.1:{port}/dashboard/", timeout=2) as response:
                            if b"PACS Perde" in response.read():
                                return
                    except OSError:
                        time.sleep(0.5)
                raise OSError("The CUDA backend did not start")
            finally:
                if process.poll() is None:
                    process.kill()


def provision_cuda(manifest_path: Path, root: Path) -> Path:
    manifest = read_manifest(manifest_path)
    root.mkdir(parents=True, exist_ok=True)
    destination = root / manifest["version"]
    for path in (root, destination):
        if path.exists() and getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("CUDA runtime directory is a reparse point")
    if destination.exists():
        if all((destination / name).is_file() for name in REQUIRED_FILES):
            probe_windows_backend(destination)
            return destination
        raise OSError("The existing versioned CUDA directory is incomplete")

    required = sum(part["size"] for part in manifest["parts"]) + manifest["unpacked_size"] + 64 * BLOCK_SIZE
    if shutil.disk_usage(root).free < required:
        raise OSError("Insufficient space for the CUDA runtime")
    with TemporaryDirectory(prefix=".pacs-cuda-", dir=root) as temporary:
        stage = Path(temporary)
        archive = stage / "runtime.zip"
        bundle = stage / "runtime"
        download_archive(archive, manifest)
        print("Verifying and unpacking the CUDA runtime", flush=True)
        unpack_archive(archive, bundle, manifest["unpacked_size"])
        probe_windows_backend(bundle)
        bundle.rename(destination)
    return destination


def setup_cuda(manifest_path: Path, root: Path, data_dir: Path) -> int:
    try:
        mode = os.getenv("PACS_COMPUTE_MODE")
        config_path = data_dir / "config.json"
        if mode is None and config_path.is_file():
            mode = json.loads(config_path.read_text(encoding="utf-8-sig")).get("COMPUTE_MODE")
        if str(mode or "auto").strip().lower() != "auto" or not compatible_cuda_device():
            return 2
        provision_cuda(manifest_path, root)
        return 0
    except (AttributeError, BadZipFile, OSError, ValueError) as error:
        print(f"Optional CUDA setup unavailable: {error}", flush=True)
        return 1
