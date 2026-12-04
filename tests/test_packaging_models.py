import hashlib
from pathlib import Path
from zipfile import ZipFile

import pytest

from scripts.prepare_ocr_models import stage_model


def test_corrupt_download_cannot_replace_cached_model(tmp_path):
    model = tmp_path / "models" / "example.pth"
    model.parent.mkdir()
    model.write_bytes(b"previous incomplete download")
    archive = tmp_path / "model.zip"
    with ZipFile(archive, "w") as zipped:
        zipped.writestr(model.name, b"wrong data")

    with pytest.raises(ValueError, match="SHA-256"):
        stage_model(model, archive.as_uri(), hashlib.sha256(b"trusted").hexdigest())

    assert model.read_bytes() == b"previous incomplete download"


def test_copy_valid_model_from_cache_without_network(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    model = tmp_path / "models" / "example.pth"
    (cache / model.name).write_bytes(b"trusted")

    stage_model(
        model, Path("missing.zip").absolute().as_uri(),
        hashlib.sha256(b"trusted").hexdigest(), cache,
    )

    assert model.read_bytes() == b"trusted"
