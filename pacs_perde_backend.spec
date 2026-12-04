# -*- mode: python ; coding: utf-8 -*-
import importlib.util
import os
import sys
from importlib.metadata import distribution
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata


root = Path(SPECPATH).resolve()
target = os.environ.get("PACS_BUILD_TARGET", "cpu")
ort_package = "onnxruntime-gpu" if target == "cuda" else "onnxruntime"
model_dir = Path(os.environ.get("PACS_BUILD_MODELS", root / "build" / "ocr-models"))
model_names = ("craft_mlt_25k.pth", "english_g2.pth", "latin_g2.pth")


def installed_license_files():
    pending = []
    for file in (root / "requirements.txt", root / f"requirements-{target}.txt"):
        for line in file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-")):
                pending.append(Requirement(line).name)
    pending.append("PyInstaller")

    seen = set()
    while pending:
        name = canonicalize_name(pending.pop())
        if name in seen:
            continue
        seen.add(name)
        package = distribution(name)
        if name != "pyinstaller":
            for dependency in package.requires or ():
                requirement = Requirement(dependency)
                if requirement.marker is None or requirement.marker.evaluate():
                    pending.append(requirement.name)

        for file in package.files or ():
            directory, *relative = file.parts
            if not relative or not directory.endswith(".dist-info"):
                continue
            filename = relative[-1].lower()
            if (
                "licenses" in (part.lower() for part in relative[:-1])
                or filename.startswith(("license", "licence", "copying", "notice", "third_party"))
            ):
                source = package.locate_file(file)
                if source.is_file():
                    destination = Path("licenses", name, *relative[:-1])
                    yield str(source), destination.as_posix()


datas = [
    (str(root / "backend" / "app" / "static" / "index.html"), "backend/app/static"),
    (str(root / "backend" / "app" / "static" / "translations.js"), "backend/app/static"),
    (str(root / "profiles" / "research-deid-v1.yaml"), "profiles"),
    (str(root / "profiles" / "test-fast-deid.yaml"), "profiles"),
    (str(root / "LICENSE"), "licenses/pacs-perde"),
    (str(Path(sys.base_prefix) / "LICENSE.txt"), "licenses/cpython"),
    *((str(model_dir / name), "models") for name in model_names),
]
datas += copy_metadata("easyocr") + copy_metadata("torch") + copy_metadata("torchvision")
datas += copy_metadata(ort_package)
datas += list(installed_license_files())

hiddenimports = [
    "uvicorn.lifespan.on",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
]
binaries = collect_dynamic_libs("torchvision", search_patterns=["*.dll", "*.pyd"])
if importlib.util.find_spec("rapidocr_onnxruntime"):
    datas += collect_data_files("rapidocr_onnxruntime")
    hiddenimports += collect_submodules("rapidocr_onnxruntime")

a = Analysis(
    [str(root / "run_server.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="pacs_perde_backend",
    console=True,
    upx=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    name="pacs_perde_backend",
    upx=False,
)
