"""Stage the EasyOCR release weights used by the built-in profiles."""

import argparse
import hashlib
import os
import shutil
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from urllib.request import urlopen
from zipfile import ZipFile


EASYOCR_RELEASES = "https://github.com/JaidedAI/EasyOCR/releases/download"
MODELS = {
    "craft_mlt_25k.pth": (
        "pre-v1.1.6/craft_mlt_25k.zip",
        "4a5efbfb48b4081100544e75e1e2b57f8de3d84f213004b14b85fd4b3748db17",
    ),
    "english_g2.pth": (
        "v1.3/english_g2.zip",
        "e2272681d9d67a04e2dff396b6e95077bc19001f8f6d3593c307b9852e1c29e8",
    ),
    "latin_g2.pth": (
        "v1.3/latin_g2.zip",
        "aaa95be1c4a9cb3496879bed7c520886ce1164f89e026f0c54488394e74e8c55",
    ),
}


def has_expected_hash(path: Path, expected: str) -> bool:
    if not path.is_file():
        return False
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest() == expected


def stage_model(destination: Path, url: str, digest: str, cache: Path | None = None) -> None:
    if has_expected_hash(destination, digest):
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        staged = Path(temporary.name)

    try:
        cached_model = cache / destination.name if cache else None
        if cached_model is not None and has_expected_hash(cached_model, digest):
            shutil.copyfile(cached_model, staged)
        else:
            with TemporaryFile() as archive, urlopen(url, timeout=120) as download:
                shutil.copyfileobj(download, archive)
                with ZipFile(archive) as zipped, zipped.open(destination.name) as model:
                    with staged.open("wb") as target:
                        shutil.copyfileobj(model, target)

        if not has_expected_hash(staged, digest):
            raise ValueError(f"SHA-256 mismatch for {destination.name}")
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def prepare_ocr_models(destination: Path, cache: Path | None = None) -> None:
    for name, (release_path, digest) in MODELS.items():
        print(f"Preparing {name}", flush=True)
        stage_model(destination / name, f"{EASYOCR_RELEASES}/{release_path}", digest, cache)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".EasyOCR" / "model")
    options = parser.parse_args()
    prepare_ocr_models(options.destination, options.cache)
