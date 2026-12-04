import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from backend.app import windows_cuda


def write_payload(tmp_path, *, extra_name=None):
    archive = io.BytesIO()
    names = tuple(windows_cuda.REQUIRED_FILES)
    with ZipFile(archive, "w") as zipped:
        for name in names:
            zipped.writestr(name, b"fixture")
        if extra_name:
            zipped.writestr(extra_name, b"fixture")
    content = archive.getvalue()
    middle = len(content) // 2
    pieces = {f"pacs-perde-cuda.part{i:02}": data for i, data in enumerate(
        (content[:middle], content[middle:]), 1
    )}
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "version": "v1.0.1",
        "unpacked_size": 7 * (len(names) + bool(extra_name)),
        "parts": [
            {"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in pieces.items()
        ],
    }), encoding="utf-8")
    return manifest, pieces


def test_verified_install_is_atomic_and_reusable(tmp_path, monkeypatch):
    manifest, pieces = write_payload(tmp_path)
    downloads = []

    def download(url, **_):
        name = url.rsplit("/", 1)[1]
        downloads.append(name)
        return io.BytesIO(pieces[name])

    monkeypatch.setattr(windows_cuda, "urlopen", download)
    monkeypatch.setattr(windows_cuda, "probe_windows_backend", lambda directory: None)
    root = tmp_path / "cuda"
    bundle = windows_cuda.provision_cuda(manifest, root)
    assert bundle == root / "v1.0.1"
    assert all((bundle / name).read_bytes() == b"fixture" for name in windows_cuda.REQUIRED_FILES)
    assert windows_cuda.provision_cuda(manifest, root) == bundle
    assert downloads == list(pieces)
    assert list(root.iterdir()) == [bundle]


@pytest.mark.parametrize("failure", ["corrupt", "unsafe-path", "offline", "probe"])
def test_failed_install_leaves_no_active_runtime(tmp_path, monkeypatch, failure):
    manifest, pieces = write_payload(
        tmp_path, extra_name="_internal/../pacs_perde.db" if failure == "unsafe-path" else None,
    )

    def download(url, **_):
        content = pieces[url.rsplit("/", 1)[1]]
        if failure == "offline":
            raise OSError("network unavailable")
        return io.BytesIO(b"\x00" * len(content) if failure == "corrupt" else content)

    def probe(_):
        if failure == "probe":
            raise OSError("backend did not start")

    monkeypatch.setattr(windows_cuda, "urlopen", download)
    monkeypatch.setattr(windows_cuda, "probe_windows_backend", probe)
    root = tmp_path / "cuda"
    with pytest.raises((ValueError, OSError)):
        windows_cuda.provision_cuda(manifest, root)
    assert list(root.iterdir()) == []


def test_cpu_mode_skips_driver_probe_and_download(tmp_path, monkeypatch):
    monkeypatch.setenv("PACS_COMPUTE_MODE", "cpu")

    def unexpected_probe():
        pytest.fail("CPU mode queried the GPU")

    monkeypatch.setattr(windows_cuda, "compatible_cuda_device", unexpected_probe)
    assert windows_cuda.setup_cuda(tmp_path / "missing.json", tmp_path / "cuda", tmp_path) == 2
