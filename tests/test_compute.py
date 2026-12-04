from unittest.mock import Mock

import numpy as np
import pytest

from backend.app.ocr import compute, preprocess, reader


def test_cpu_mode_skips_cuda_discovery(monkeypatch):
    monkeypatch.setattr(compute, "COMPUTE_MODE", "cpu")
    probe = Mock(side_effect=AssertionError("CPU mode must not query CUDA"))
    monkeypatch.setattr(compute, "cuda_memory", probe)

    plan = compute.plan_ocr((768, 1024), allow_gpu=True)

    assert plan.batch_size == 1
    assert not plan.gpu
    probe.assert_not_called()


def test_automatic_mode_adapts_between_images(monkeypatch):
    monkeypatch.setattr(compute, "COMPUTE_MODE", "auto")
    gib = 1024**3
    monkeypatch.setattr(compute, "cuda_memory", Mock(side_effect=[
        (6 * gib, 8 * gib), (2 * gib, 8 * gib), (gib // 2, 8 * gib), (5 * gib, 8 * gib),
    ]))

    fast, small, cpu, available_again = [compute.plan_ocr((768, 1024), True) for _ in range(4)]

    assert fast.gpu and small.gpu and available_again.gpu
    assert fast.batch_size > small.batch_size >= 1
    assert not cpu.gpu and cpu.batch_size == 1


def test_gpu_failure_retries_same_pixels_on_cpu(monkeypatch):
    monkeypatch.setattr(reader.compute, "plan_ocr", lambda *args: compute.OcrPlan(gpu=True, batch_size=8))
    get_reader = Mock(side_effect=["gpu-reader", "cpu-reader"])
    detect = Mock(side_effect=[RuntimeError("CUDA out of memory"), [{"text": "result"}]])
    release = Mock()
    monkeypatch.setattr(reader, "get_reader", get_reader)
    monkeypatch.setattr(reader, "detect_text", detect)
    monkeypatch.setattr(reader, "release_gpu_readers", release)
    image = np.zeros((768, 1024), dtype=np.uint8)

    result = reader.detect_text_adaptive(image, ["en"], allow_gpu=True)

    assert result == [{"text": "result"}]
    assert [call.kwargs["gpu"] for call in get_reader.call_args_list] == [True, False]
    assert [call.kwargs.get("batch_size", 1) for call in detect.call_args_list] == [8, 1]
    assert all(call.args[0] is image for call in detect.call_args_list)
    release.assert_called_once()


@pytest.mark.parametrize("allow_gpu", [True, False])
def test_no_cuda_uses_cpu(monkeypatch, allow_gpu):
    monkeypatch.setattr(compute, "COMPUTE_MODE", "auto")
    monkeypatch.setattr(compute, "cuda_memory", lambda: None)
    assert not compute.plan_ocr((1024, 1024), allow_gpu).gpu


def test_data_directory_isolates_config_and_state(monkeypatch, tmp_path):
    from backend.app import config_loader

    (tmp_path / "config.json").write_text('{"COMPUTE_MODE":"auto","PORT":18000}', encoding="utf-8")
    monkeypatch.setenv("PACS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PACS_COMPUTE_MODE", "cpu")

    settings = config_loader.load_config()

    assert settings["COMPUTE_MODE"] == "cpu"
    assert settings["PORT"] == 18000
    assert settings["DATABASE_PATH"] == str(tmp_path / "pacs_perde.db")
    assert settings["EXPORTS_DIR"] == str(tmp_path / "exports")


def test_yolo_cpu_mode_excludes_cuda_provider(monkeypatch):
    import onnxruntime

    monkeypatch.setattr(compute, "COMPUTE_MODE", "cpu")
    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"])
    make_session = Mock()
    monkeypatch.setattr(onnxruntime, "InferenceSession", make_session)

    preprocess.YOLOv8SegONNX("test.onnx", use_gpu=True)

    make_session.assert_called_once_with("test.onnx", providers=["CPUExecutionProvider"])


def test_yolo_cuda_failure_retries_on_cpu(monkeypatch, tmp_path):
    from backend.app import config

    path = tmp_path / "test.onnx"
    path.touch()
    monkeypatch.setattr(config, "SEGMENTATION_MODEL_PATH", path)
    monkeypatch.setattr(compute, "gpu_budget", lambda: 2 * preprocess._SEGMENTATION_GPU_BUDGET)
    image = np.zeros((768, 1024), dtype=np.uint8)
    gpu = Mock()
    gpu.predict.side_effect = RuntimeError("GPU allocation failed")
    cpu = Mock()
    cpu.predict.return_value = image
    get_model = Mock(side_effect=[gpu, cpu])
    monkeypatch.setattr(preprocess, "get_seg_session", get_model)
    monkeypatch.setattr(preprocess, "_gpu_seg_session", gpu)

    assert preprocess.predict_viewport(image) is image
    assert [call.kwargs.get("use_gpu", False) for call in get_model.call_args_list] == [True, False]
    assert preprocess._gpu_seg_session is None
