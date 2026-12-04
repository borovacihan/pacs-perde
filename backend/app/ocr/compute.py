from dataclasses import dataclass
import logging
from threading import RLock

from backend.app.config import COMPUTE_MODE


logger = logging.getLogger(__name__)
MIB = 1024**2
gpu_work_lock = RLock()


@dataclass(frozen=True)
class OcrPlan:
    gpu: bool = False
    batch_size: int = 1


def cuda_memory() -> tuple[int, int] | None:
    """Read currently available VRAM and total capacity on the active CUDA device."""
    try:
        import torch

        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            # PyTorch can reuse its inactive allocations even if the driver counts them as used.
            inactive = torch.cuda.memory_reserved() - torch.cuda.memory_allocated()
            return min(total, free + max(0, inactive)), total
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
