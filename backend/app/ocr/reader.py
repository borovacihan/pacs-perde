import easyocr
import logging
import threading
from typing import List, Dict, Any
import numpy as np
from backend.app.config import OCR_ENGINE, MODELS_DIR, ALLOW_MODEL_DOWNLOAD
from backend.app.ocr import compute

logger = logging.getLogger(__name__)

# Singletons for different language configs to avoid reloading weights
_readers: Dict[str, Any] = {}
_readers_lock = threading.Lock()
_inference_lock = threading.Lock()

def get_easyocr_reader(languages: List[str], gpu: bool = False) -> easyocr.Reader:
    """
    Helper to instantiate the classic EasyOCR Reader.
    """
    logger.info(f"Initializing EasyOCR Reader for languages={languages} (GPU={gpu})...")
    try:
        import torch
        torch.set_num_threads(1)
        logger.info("Set PyTorch num_threads to 1 to prevent 100% CPU hogging.")
    except Exception as torch_err:
        logger.warning("Could not set PyTorch num_threads (%s)", type(torch_err).__name__)
    
    return easyocr.Reader(
        languages,
        gpu=gpu,
        model_storage_directory=str(MODELS_DIR),
        download_enabled=ALLOW_MODEL_DOWNLOAD,
        verbose=False
    )

def get_reader(languages: List[str], gpu: bool = False) -> Any:
    """
    Returns a cached Reader instance (EasyOCR or RapidOCR) based on OCR_ENGINE.
    Lazy initializes if it doesn't exist yet. Thread-safe.
    """
    # Create a unique key for caching
    gpu = gpu and compute.COMPUTE_MODE != "cpu"
    lang_key = ",".join(sorted(languages)) + f"_gpu={gpu}_engine={OCR_ENGINE}"
    
    with _readers_lock:
        if lang_key not in _readers:
            if OCR_ENGINE == "paddleocr":
                logger.info(f"Initializing PaddleOCR (RapidOCR) Reader (GPU={gpu})...")
                try:
                    from rapidocr_onnxruntime import RapidOCR
                    _readers[lang_key] = RapidOCR(det_use_cuda=gpu, cls_use_cuda=gpu, rec_use_cuda=gpu)
                    logger.info("PaddleOCR (RapidOCR) Reader initialized and cached.")
                except Exception as error:
                    logger.error("Could not initialize RapidOCR, using EasyOCR (%s)", type(error).__name__)
                    _readers[lang_key] = get_easyocr_reader(languages, gpu)
            else:
                _readers[lang_key] = get_easyocr_reader(languages, gpu)
        return _readers[lang_key]

def release_gpu_readers() -> None:
    with _readers_lock:
        keys = [key for key in _readers if "_gpu=True_" in key]
        for key in keys:
            del _readers[key]
    if keys:
        compute.empty_cuda_cache()


def detect_text_adaptive(
    image: np.ndarray,
    languages: List[str],
    allow_gpu: bool,
    ocr_config: Dict[str, Any] | None = None,
) -> List[Dict[str, Any]]:
    with compute.gpu_work_lock:
        plan = compute.plan_ocr(image.shape, allow_gpu)
        if plan.gpu:
            try:
                return detect_text(image, get_reader(languages, gpu=True), ocr_config, batch_size=plan.batch_size)
            except (RuntimeError, ValueError, OSError, MemoryError) as error:
                logger.warning("GPU OCR failed, retrying this image on CPU (%s)", type(error).__name__)
        release_gpu_readers()
        return detect_text(image, get_reader(languages, gpu=False), ocr_config)


def detect_text(
    image: np.ndarray, reader: Any, ocr_config: Dict[str, Any] | None = None, *, batch_size: int = 1
) -> List[Dict[str, Any]]:
    """
    Runs text detection and recognition on the preprocessed image using the loaded engine.
    Returns standard list of dicts: {
        "bbox": [[x1, y1], [x2, y2], [x3, y3], [x4, y4]],
        "text": str,
        "confidence": float
    }
    """
    is_rapidocr = (type(reader).__name__ == "RapidOCR")

    if is_rapidocr:
        logger.debug("Running PaddleOCR (RapidOCR) inference on image...")
        with _inference_lock:
            if hasattr(reader, "text_rec"):
                reader.text_rec.rec_batch_num = batch_size
            # RapidOCR is callable
            results, elapse = reader(image)
            
        detections = []
        if results:
            for bbox, text, confidence in results:
                # Convert float32 or np.float32 types to standard Python floats/ints
                formatted_bbox = [[int(pt[0]), int(pt[1])] for pt in bbox]
                detections.append({
                    "bbox": formatted_bbox,
                    "text": text.strip() if text else "",
                    "confidence": float(confidence)
                })
        logger.debug(f"Detected {len(detections)} text bounding boxes via PaddleOCR.")
        return detections

    # EasyOCR Fallback / Standard Path
    logger.debug("Running EasyOCR inference on image...")
    ocr_config = ocr_config or {}
    readtext_kwargs = {
        "decoder": ocr_config.get("decoder", "beamsearch"),
        "beamWidth": int(ocr_config.get("beam_width", 5)),
        "batch_size": batch_size,
        "text_threshold": float(ocr_config.get("text_threshold", 0.6)),
        "low_text": float(ocr_config.get("low_text", 0.3)),
        "link_threshold": float(ocr_config.get("link_threshold", 0.3)),
        "contrast_ths": float(ocr_config.get("contrast_ths", 0.05)),
        "adjust_contrast": float(ocr_config.get("adjust_contrast", 0.7)),
        "add_margin": float(ocr_config.get("add_margin", 0.1)),
    }
    
    with _inference_lock:
        results = reader.readtext(image, **readtext_kwargs)
    
    detections = []
    for bbox, text, confidence in results:
        formatted_bbox = [[int(pt[0]), int(pt[1])] for pt in bbox]
        detections.append({
            "bbox": formatted_bbox,
            "text": text.strip() if text else "",
            "confidence": float(confidence)
        })
        
    logger.debug(f"Detected {len(detections)} text bounding boxes via EasyOCR.")
    return detections
