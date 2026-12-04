import ctypes
from dataclasses import dataclass
from functools import lru_cache
import logging
import sys
from threading import RLock

from backend.app.config import COMPUTE_MODE


logger = logging.getLogger(__name__)
MIB = 1024**2
gpu_work_lock = RLock()
_WINDOWS = sys.platform == "win32"
_NVML_DRIVER = "nvml.dll"
_LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x800


@dataclass(frozen=True)
class OcrPlan:
    gpu: bool = False
    batch_size: int = 1


class _NvmlMemory(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


class _WindowsNvml:
    def __init__(self, library: ctypes.CDLL):
        self.library = library
        self.handles: dict[str, ctypes.c_void_p] = {}
        library.nvmlInit_v2.argtypes = []
        library.nvmlInit_v2.restype = ctypes.c_int
        library.nvmlDeviceGetHandleByUUID.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        library.nvmlDeviceGetHandleByUUID.restype = ctypes.c_int
        library.nvmlDeviceGetMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_NvmlMemory)]
        library.nvmlDeviceGetMemoryInfo.restype = ctypes.c_int
        if library.nvmlInit_v2() != 0:
            raise RuntimeError("NVML initialization failed")

    def free_bytes(self, device_uuid: str) -> int | None:
        if not device_uuid.startswith("GPU-"):
            device_uuid = f"GPU-{device_uuid}"
        handle = self.handles.get(device_uuid)
        if handle is None:
            handle = ctypes.c_void_p()
            status = self.library.nvmlDeviceGetHandleByUUID(device_uuid.encode("ascii"), ctypes.byref(handle))
            if status != 0 or not handle.value:
                return None
            self.handles[device_uuid] = handle

        memory = _NvmlMemory()
        status = self.library.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory))
        if status != 0 or not memory.total or memory.free > memory.total:
            return None
        return memory.free


@lru_cache(maxsize=1)
def _load_windows_nvml() -> _WindowsNvml | None:
    try:
        # Load the installed NVIDIA driver, without searching the application or current directory.
        library = ctypes.CDLL(_NVML_DRIVER, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)
        return _WindowsNvml(library)
    except (AttributeError, OSError, RuntimeError) as error:
        logger.debug("Windows NVML unavailable (%s)", type(error).__name__)
        return None


def cuda_memory() -> tuple[int, int] | None:
    """Read currently available VRAM and total capacity on the active CUDA device."""
    try:
        import torch

        if torch.cuda.is_available():
            device = torch.cuda.current_device() if _WINDOWS else None
            free, total = torch.cuda.mem_get_info(device)
            # PyTorch can reuse its inactive allocations even if the driver counts them as used.
            inactive = torch.cuda.memory_reserved(device) - torch.cuda.memory_allocated(device)
            available = min(total, free + max(0, inactive))
            if _WINDOWS:
                nvml = _load_windows_nvml()
                if nvml is not None:
                    try:
                        device_uuid = str(torch.cuda.get_device_properties(device).uuid)
                        physical_free = nvml.free_bytes(device_uuid)
                        if physical_free is not None:
                            # Preserve room on the physical adapter even with a warm PyTorch cache.
                            available = min(available, physical_free)
                    except (AttributeError, OSError, RuntimeError, UnicodeError) as error:
                        logger.debug("Windows NVML device query unavailable (%s)", type(error).__name__)
            return available, total
    except (ImportError, RuntimeError, OSError) as error:
        logger.debug("CUDA memory query unavailable (%s)", type(error).__name__)
    return None


def gpu_budget(allow_gpu: bool = True) -> int:
    if COMPUTE_MODE == "cpu" or not allow_gpu:
        return 0

    memory = cuda_memory()
    if memory is None:
        return 0

    free, total = memory
    reserve = max(384 * MIB, total // 10)
    return max(0, free - reserve)


def plan_ocr(shape: tuple[int, ...], allow_gpu: bool) -> OcrPlan:
    height, width = shape[:2]
    # EasyOCR scales the longest detector dimension to a 2560 px canvas.
    scale = min(1, 2560 / max(1, height, width))
    detector_pixels = int(height * scale) * int(width * scale)
    minimum = 768 * MIB + detector_pixels * 192
    budget = gpu_budget(allow_gpu)
    if budget < minimum:
        return OcrPlan()

    return OcrPlan(gpu=True, batch_size=min(8, 1 + (budget - minimum) // (384 * MIB)))


def empty_cuda_cache() -> None:
    try:
        import torch

        if torch.cuda.is_initialized():
            torch.cuda.empty_cache()
    except (ImportError, RuntimeError, OSError) as error:
        logger.debug("Could not release cached CUDA memory (%s)", type(error).__name__)
