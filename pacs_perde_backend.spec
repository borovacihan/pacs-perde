# -*- mode: python ; coding: utf-8 -*-
import importlib.util
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata


root = Path(SPECPATH).resolve()
model_dir = Path(os.environ.get("PACS_BUILD_MODELS", root / "build" / "ocr-models"))
model_names = ("craft_mlt_25k.pth", "english_g2.pth", "latin_g2.pth")
datas = [
    (str(root / "backend" / "app" / "static" / "index.html"), "backend/app/static"),
    (str(root / "backend" / "app" / "static" / "translations.js"), "backend/app/static"),
    (str(root / "profiles" / "research-deid-v1.yaml"), "profiles"),
    (str(root / "profiles" / "test-fast-deid.yaml"), "profiles"),
    *((str(model_dir / name), "models") for name in model_names),
]
datas += copy_metadata("easyocr") + copy_metadata("torch") + copy_metadata("torchvision")
datas += copy_metadata("onnxruntime-gpu")

hiddenimports = [
    "uvicorn.lifespan.on",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
]
if importlib.util.find_spec("rapidocr_onnxruntime"):
    datas += collect_data_files("rapidocr_onnxruntime")
    hiddenimports += collect_submodules("rapidocr_onnxruntime")

a = Analysis(
    [str(root / "run_server.py")],
    pathex=[str(root)],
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
