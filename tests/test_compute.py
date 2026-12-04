import ctypes
from types import SimpleNamespace
from unittest.mock import Mock, call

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


@pytest.fixture
def cuda_telemetry(monkeypatch):
    import torch

    mib = 1024**2
    devices = [
        "12345678-abcd-ef01-2345-123456789abc",
        "GPU-87654321-1234-abcd-9876-fedcba987654",
    ]
    cuda = SimpleNamespace(
        is_available=lambda: True,
        current_device=Mock(return_value=0),
        get_device_properties=lambda index=None: SimpleNamespace(uuid=devices[index or 0]),
        mem_get_info=Mock(return_value=(3_000 * mib, 6_144 * mib)),
        memory_reserved=Mock(return_value=800 * mib),
        memory_allocated=Mock(return_value=300 * mib),
    )
    monkeypatch.setattr(torch, "cuda", cuda)
    monkeypatch.setattr(compute, "_WINDOWS", True)
    monkeypatch.setattr(compute, "COMPUTE_MODE", "auto")
    return cuda


@pytest.fixture
def nvml_driver(monkeypatch):
    def device_by_uuid(uuid, pointer):
        handles = {
            b"GPU-12345678-abcd-ef01-2345-123456789abc": 42,
            b"GPU-87654321-1234-abcd-9876-fedcba987654": 24,
        }
        if uuid not in handles:
            return 6
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p))[0] = handles[uuid]
        return 0

    driver = SimpleNamespace(
        nvmlInit_v2=Mock(return_value=0),
        nvmlDeviceGetHandleByUUID=Mock(side_effect=device_by_uuid),
        nvmlDeviceGetMemoryInfo=Mock(),
    )
    load = Mock(return_value=driver)
    monkeypatch.setattr(ctypes, "CDLL", load)
    compute._load_windows_nvml.cache_clear()
    yield driver, load
    compute._load_windows_nvml.cache_clear()


def test_windows_gpu_budget_rechecks_physical_pressure_without_adding_cuda_cache(cuda_telemetry, nvml_driver):
    driver, load = nvml_driver
    readings = iter((3_000, 1_091, 0, 3_000))

    def read_memory(handle, pointer):
        mib = 1024**2
        free = next(readings)
        assert handle.value == 42
        values = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulonglong))
        values[0], values[1], values[2] = 6_144 * mib, free * mib, (6_144 - free) * mib
        return 0

    driver.nvmlDeviceGetMemoryInfo.side_effect = read_memory
    before, loaded, exhausted, after = [compute.plan_ocr((400, 800), True) for _ in range(4)]

    assert [plan.gpu for plan in (before, loaded, exhausted, after)] == [True, False, False, True]
    load.assert_called_once_with("nvml.dll", winmode=0x800)
    driver.nvmlInit_v2.assert_called_once_with()
    assert driver.nvmlDeviceGetHandleByUUID.call_count == 1
    assert driver.nvmlDeviceGetMemoryInfo.call_count == 4


def test_windows_gpu_budget_matches_active_cuda_device_by_uuid(cuda_telemetry, nvml_driver):
    driver, _ = nvml_driver

    def read_memory(handle, pointer):
        mib = 1024**2
        free = {42: 800, 24: 5_000}[handle.value]
        values = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_ulonglong))
        values[0], values[1], values[2] = 6_144 * mib, free * mib, (6_144 - free) * mib
        return 0

    driver.nvmlDeviceGetMemoryInfo.side_effect = read_memory
    assert not compute.plan_ocr((400, 800), True).gpu
    cuda_telemetry.current_device.return_value = 1
    assert compute.cuda_memory() == (3_500 * 1024**2, 6_144 * 1024**2)
    assert cuda_telemetry.mem_get_info.call_args == call(1)
    assert cuda_telemetry.memory_allocated.call_args == call(1)
    assert [current.args[0] for current in driver.nvmlDeviceGetHandleByUUID.call_args_list] == [
        b"GPU-12345678-abcd-ef01-2345-123456789abc",
        b"GPU-87654321-1234-abcd-9876-fedcba987654",
    ]


@pytest.mark.parametrize("failure", ["missing-dll", "init", "unknown-device", "missing-memory"])
def test_windows_unavailable_nvml_uses_current_cuda_estimate(cuda_telemetry, nvml_driver, failure):
    driver, load = nvml_driver
    if failure == "missing-dll":
        load.side_effect = OSError("Driver NVML not installed")
    elif failure == "init":
        driver.nvmlInit_v2.return_value = 1
    elif failure == "unknown-device":
        driver.nvmlDeviceGetHandleByUUID.side_effect = None
        driver.nvmlDeviceGetHandleByUUID.return_value = 6
    else:
        driver.nvmlDeviceGetMemoryInfo.return_value = 3

    assert compute.cuda_memory() == (3_500 * 1024**2, 6_144 * 1024**2)
    load.assert_called_once()


def test_non_windows_budget_never_loads_nvml(monkeypatch, cuda_telemetry, nvml_driver):
    monkeypatch.setattr(compute, "_WINDOWS", False)
    _, load = nvml_driver

    assert compute.cuda_memory() == (3_500 * 1024**2, 6_144 * 1024**2)
    load.assert_not_called()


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
