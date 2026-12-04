"""Verify the frozen app in CPU mode using a synthetic loopback Orthanc fixture."""

import argparse
import io
import json
import os
import socket
import sqlite3
import subprocess
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont

from prepare_ocr_models import MODELS, has_expected_hash


class OrthancFixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.request_paths.append(self.path)
        responses = {
            "/system": {"Version": "synthetic-fixture"},
            "/instances/synthetic-instance": {"ParentSeries": "synthetic-series"},
            "/series/synthetic-series": {"ParentStudy": "synthetic-study"},
            "/studies/synthetic-mixed-study/instances": [
                {"ID": "synthetic-instance", "ParentSeries": "synthetic-series"},
                {"ID": "synthetic-document", "ParentSeries": "synthetic-document-series"},
            ],
            "/instances/synthetic-instance/simplified-tags": {
                "Rows": "400", "Columns": "800", "Modality": "US", "PatientID": "123456",
            },
            "/instances/synthetic-document/simplified-tags": {"Modality": "SR"},
        }
        if self.path == "/instances/synthetic-instance/frames/0/preview":
            content_type, content = "image/png", make_synthetic_preview()
        elif self.path in responses:
            content_type, content = "application/json", json.dumps(responses[self.path]).encode()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *_arguments):
        pass


def make_synthetic_preview() -> bytes:
    frame = Image.new("RGB", (800, 400), "black")
    draw = ImageDraw.Draw(frame)
    draw.rectangle((245, 130, 740, 365), fill=(110, 110, 110))
    draw.text((35, 24), "PATIENT ID 123456", font=ImageFont.load_default(size=38), fill="white")
    with io.BytesIO() as encoded:
        frame.save(encoded, "PNG")
        return encoded.getvalue()


def json_response(request):
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def verify_bundle(bundle: Path, target: str) -> None:
    internal = bundle / "_internal"
    for model_name, (_, digest) in MODELS.items():
        assert has_expected_hash(internal / "models" / model_name, digest), model_name
    cuda_target = target == "cuda"
    assert (internal / "torch" / "lib" / "torch_cuda.dll").is_file() == cuda_target
    assert (internal / "onnxruntime" / "capi" / "onnxruntime_providers_cuda.dll").is_file() == cuda_target
    assert not (bundle / "config.json").exists() and not (bundle / "pacs_perde.db").exists()

    with TemporaryDirectory(prefix="pacs-frozen-smoke-") as temporary:
        state = Path(temporary)
        with ThreadingHTTPServer(("127.0.0.1", 0), OrthancFixture) as orthanc:
            orthanc.request_paths = []
            threading.Thread(target=orthanc.serve_forever, daemon=True).start()
            try:
                verify_running_app(bundle, state, orthanc)
            finally:
                orthanc.shutdown()


def verify_running_app(bundle: Path, state: Path, orthanc: ThreadingHTTPServer) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    environment = dict(
        os.environ,
        PACS_DATA_DIR=str(state),
        EASYOCR_MODULE_PATH=str(state / "easyocr"),
        PACS_BIND_HOST="127.0.0.1",
        PACS_PERDE_PORT=str(port),
        PACS_COMPUTE_MODE="cpu",
        CUDA_VISIBLE_DEVICES="-1",
        ORTHANC_URL=f"http://127.0.0.1:{orthanc.server_port}",
        ORTHANC_USER="",
        ORTHANC_PASSWORD="",
    )
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    log = state / "frozen.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [str(bundle / "pacs_perde_backend.exe")], cwd=state, env=environment,
            stdout=output, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(120):
                if process.poll() is not None:
                    raise RuntimeError("The frozen process exited during startup")
                try:
                    health = json_response(url + "/health")
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                raise RuntimeError("The frozen process failed its health check")
            assert health["orthanc"] == "healthy (Version: synthetic-fixture)", health
            with urlopen(url + "/dashboard/", timeout=5) as response:
                assert b"PACS Perde" in response.read()
            with urlopen(url + "/dashboard/translations.js", timeout=5) as response:
                assert len(response.read()) > 1000
            assert "research-deid-v1" in json_response(url + "/pacs-perde/profiles")
            with closing(sqlite3.connect(state / "pacs_perde.db")) as database:
                assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert (state / "exports").is_dir()
            verify_non_image_rejection(url)
            assert not any(path.endswith("/preview") for path in orthanc.request_paths)
            verify_ocr_review(url)
        except Exception:
            print(log.read_text(errors="replace"))
            raise
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


def run_review_job(url: str, resource_type: str, resource_id: str) -> tuple[str, dict]:
    request = Request(
        url + "/pacs-perde/jobs",
        data=json.dumps({
            "resourceType": resource_type, "resourceIds": [resource_id],
            "mode": "review", "profile": "test-fast-deid",
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    job_url = url + "/pacs-perde/jobs/" + json_response(request)["jobId"]
    for _ in range(120):
        job = json_response(job_url)
        if job["status"] in {"review_required", "completed", "failed"}:
            return job_url, job
        time.sleep(0.5)
    raise RuntimeError(f"The smoke-test job did not finish: {job}")


def verify_non_image_rejection(url: str) -> None:
    job_url, job = run_review_job(url, "study", "synthetic-mixed-study")
    assert job["status"] == "failed" and "image pixels" in (job["errorMessage"] or ""), job
    assert job["processedInstances"] == 0 and not json_response(job_url + "/review"), job


def verify_ocr_review(url: str) -> None:
    job_url, job = run_review_job(url, "instance", "synthetic-instance")
    assert job["status"] == "review_required", job
    detections = json_response(job_url + "/review")
    assert any("123456" in (row["detectedText"] or "") for row in detections), detections


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?")
    parser.add_argument("--target", choices=("cpu", "cuda"), default="cpu")
    options = parser.parse_args()
    target_directory = "cpu" if options.target == "cpu" else "full-cuda"
    bundle = options.bundle or Path("dist/windows", target_directory, "pacs_perde_backend")
    verify_bundle(bundle.resolve(), options.target)
    print(f"Frozen Windows {options.target.upper()} bundle passed the CPU smoke test.")
