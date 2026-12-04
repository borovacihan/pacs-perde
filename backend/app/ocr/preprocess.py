import cv2
from backend.app.ocr import compute
import numpy as np
import logging
import threading
from typing import Tuple, Dict, Any, List, Optional

logger = logging.getLogger(__name__)

def bytes_to_numpy_image(img_bytes: bytes) -> np.ndarray:
    """
    Decodes raw PNG/JPEG bytes from Orthanc preview into a NumPy array.
    """
    nparr = np.frombuffer(img_bytes, np.uint8)
    image = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Failed to decode image bytes using OpenCV.")
    return image

def preprocess_for_ocr(image: np.ndarray, apply_clahe: bool = False) -> np.ndarray:
    """
    Preprocesses the image to improve OCR accuracy.
    By default, converts to grayscale. Optionally applies CLAHE for contrast enhancement.
    """
    # Convert to grayscale if it is BGR
    if len(image.shape) == 3 and image.shape[2] == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    else:
        gray = image.copy()
        
    if apply_clahe:
        # Create CLAHE object (Arguments: clipLimit, tileGridSize)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        gray = clahe.apply(gray)
        logger.debug("Applied CLAHE to image for OCR preprocessing.")
        
    return gray

def build_ocr_variants(image: np.ndarray, ocr_config: Dict[str, Any], phase: str = "primary") -> List[Dict[str, Any]]:
    """
    Builds multiple OCR-ready images. EasyOCR is sensitive to ultrasound UI
    contrast, so we run a small deterministic set of variants and merge the
    resulting regions later.
    """
    variants = []
    gray = preprocess_for_ocr(image, apply_clahe=False)
    variants.append({"name": "gray", "image": gray})

    use_clahe = ocr_config.get("use_clahe", True)
    use_adaptive = ocr_config.get("use_adaptive_threshold", True)
    upscale = float(ocr_config.get("upscale", 1.0))

    if phase == "fallback":
        use_clahe = ocr_config.get("fallback_use_clahe", use_clahe)
        use_adaptive = ocr_config.get("fallback_use_adaptive_threshold", use_adaptive)
        upscale = float(ocr_config.get("fallback_upscale", upscale))

    if use_clahe:
        variants.append({"name": "clahe", "image": preprocess_for_ocr(image, apply_clahe=True)})

    if use_adaptive:
        block_size = int(ocr_config.get("adaptive_block_size", 31))
        if block_size % 2 == 0:
            block_size += 1
        block_size = max(3, block_size)
        c_value = int(ocr_config.get("adaptive_c", 7))
        adaptive = cv2.adaptiveThreshold(
            gray,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            c_value,
        )
        variants.append({"name": "adaptive", "image": adaptive})

    if upscale > 1.0:
        base_variants = list(variants)
        for variant in base_variants:
            upscaled = cv2.resize(
                variant["image"],
                None,
                fx=upscale,
                fy=upscale,
                interpolation=cv2.INTER_CUBIC,
            )
            variants.append({"name": f"{variant['name']}-{upscale:g}x", "image": upscaled})

    max_variants = ocr_config.get("max_variants")
    if phase == "fallback":
        max_variants = ocr_config.get("fallback_max_variants", max_variants)
    if max_variants:
        variants = variants[: max(1, int(max_variants))]

    return variants

def get_scale_factors(dicom_width: int, dicom_height: int, image_width: int, image_height: int) -> Tuple[float, float]:
    """
    Calculates scale factors to map preview image coordinates back to original DICOM dimensions.
    """
    scale_x = dicom_width / image_width
    scale_y = dicom_height / image_height
    return scale_x, scale_y

_seg_session: Optional[Any] = None
_gpu_seg_session = None
_seg_session_lock = threading.Lock()
_SEGMENTATION_GPU_BUDGET = 1024 * compute.MIB

class YOLOv8SegONNX:
    def __init__(self, model_path: str, use_gpu: bool = False):
        import onnxruntime as ort
        logger.info(f"Loading YOLOv8-Seg ONNX Model from: {model_path}")
        available = ort.get_available_providers()
        providers = ["CPUExecutionProvider"]
        if use_gpu and compute.COMPUTE_MODE != "cpu" and "CUDAExecutionProvider" in available:
            providers.insert(0, ("CUDAExecutionProvider", {
                "gpu_mem_limit": _SEGMENTATION_GPU_BUDGET,
                "arena_extend_strategy": "kSameAsRequested",
            }))
        logger.info(f"YOLOv8-Seg ONNX session providers: {providers}")
        self.session = ort.InferenceSession(model_path, providers=providers)
        
    def letterbox(self, img, new_shape=(640, 640), color=(114, 114, 114)):
        shape = img.shape[:2]  # current shape [height, width]
        if isinstance(new_shape, int):
            new_shape = (new_shape, new_shape)

        r = min(new_shape[0] / shape[0], new_shape[1] / shape[1])
        new_unpad = int(round(shape[1] * r)), int(round(shape[0] * r))
        dw, dh = new_shape[1] - new_unpad[0], new_shape[0] - new_unpad[1]
        dw /= 2
        dh /= 2

        if shape[::-1] != new_unpad:
            img = cv2.resize(img, new_unpad, interpolation=cv2.INTER_LINEAR)
        top, bottom = int(round(dh - 0.1)), int(round(dh + 0.1))
        left, right = int(round(dw - 0.1)), int(round(dw + 0.1))
        img = cv2.copyMakeBorder(img, top, bottom, left, right, cv2.BORDER_CONSTANT, value=color)
        return img, r, (dw, dh)

    def predict(self, img: np.ndarray, conf_threshold: float = 0.25, iou_threshold: float = 0.45) -> Optional[np.ndarray]:
        """
        Executes YOLOv8-seg inference on raw BGR image.
        Returns a binary mask (255 where viewport is segmented, 0 elsewhere),
        with the exact same dimensions as the input image.
        """
        h_orig, w_orig = img.shape[:2]
        
        # 1. Letterbox preprocessing
        input_img, ratio, (dw, dh) = self.letterbox(img)
        input_img = cv2.cvtColor(input_img, cv2.COLOR_BGR2RGB)
        
        blob = input_img.astype(np.float32) / 255.0
        blob = np.transpose(blob, (2, 0, 1))  # HWC to CHW
        blob = np.expand_dims(blob, axis=0)   # CHW to NCHW
        
        # 2. Run Inference
        input_name = self.session.get_inputs()[0].name
        outputs = self.session.run(None, {input_name: blob})
        
        output0 = outputs[0]  # shape [1, 116, 8400]
        output1 = outputs[1]  # shape [1, 32, 160, 160]
        
        predictions = np.squeeze(output0).T  # shape [8400, total_features]
        total_features = predictions.shape[1]
        num_classes = total_features - 4 - 32
        
        if num_classes == 1:
            scores = predictions[:, 4]
        else:
            scores = np.max(predictions[:, 4 : 4 + num_classes], axis=1)
            
        mask_coeffs = predictions[:, 4 + num_classes :]
        
        valid_indices = scores > conf_threshold
        if not np.any(valid_indices):
            logger.warning("YOLOv8-Seg: No viewports detected with conf > threshold.")
            return None
            
        predictions = predictions[valid_indices]
        scores = scores[valid_indices]
        mask_coeffs = mask_coeffs[valid_indices]
        
        x_center = predictions[:, 0]
        y_center = predictions[:, 1]
        w = predictions[:, 2]
        h = predictions[:, 3]
        
        x1 = x_center - w / 2
        y1 = y_center - h / 2
        x2 = x_center + w / 2
        y2 = y_center + h / 2
        boxes = np.stack([x1, y1, x2, y2], axis=1)
        
        indices = cv2.dnn.NMSBoxes(
            boxes.tolist(),
            scores.tolist(),
            conf_threshold,
            iou_threshold
        )
        
        if len(indices) == 0:
            logger.warning("YOLOv8-Seg: No viewports passed NMS.")
            return None
            
        indices = np.array(indices).flatten()
        selected_boxes = boxes[indices]
        selected_coeffs = mask_coeffs[indices]
        
        protos = np.squeeze(output1)  # shape [32, 160, 160]
        c, mh, mw = protos.shape
        protos = protos.reshape(c, -1)
        
        raw_masks = selected_coeffs @ protos
        raw_masks = 1.0 / (1.0 + np.exp(-raw_masks))  # Sigmoid
        raw_masks = raw_masks.reshape(-1, mh, mw)
        
        merged_mask = np.zeros((640, 640), dtype=np.uint8)
        
        for i in range(len(selected_boxes)):
            mask_resized = cv2.resize(raw_masks[i], (640, 640), interpolation=cv2.INTER_LINEAR)
            mask_bin = (mask_resized > 0.5).astype(np.uint8) * 255
            
            bx1, by1, bx2, by2 = selected_boxes[i]
            bx1 = max(0, int(round(bx1)))
            by1 = max(0, int(round(by1)))
            bx2 = min(640, int(round(bx2)))
            by2 = min(640, int(round(by2)))
            
            crop = np.zeros((640, 640), dtype=np.uint8)
            crop[by1:by2, bx1:bx2] = 255
            
            mask_bin = cv2.bitwise_and(mask_bin, crop)
            merged_mask = cv2.bitwise_or(merged_mask, mask_bin)
            
        crop_y1 = int(round(dh))
        crop_y2 = int(round(640 - dh))
        crop_x1 = int(round(dw))
        crop_x2 = int(round(640 - dw))
        
        cropped_mask = merged_mask[crop_y1:crop_y2, crop_x1:crop_x2]
        final_mask = cv2.resize(cropped_mask, (w_orig, h_orig), interpolation=cv2.INTER_NEAREST)
        return final_mask

def get_seg_session(use_gpu: bool = False) -> Optional[YOLOv8SegONNX]:
    global _seg_session, _gpu_seg_session
    from backend.app.config import VIEWPORT_SEGMENTATION_ENGINE, SEGMENTATION_MODEL_PATH
    if VIEWPORT_SEGMENTATION_ENGINE != "yolov8_seg":
        return None
        
    with _seg_session_lock:
        cached = _gpu_seg_session if use_gpu else _seg_session
        if cached is not None:
            return cached
        if not SEGMENTATION_MODEL_PATH.is_file():
            logger.debug("Viewport model not found: %s", SEGMENTATION_MODEL_PATH)
            return None

        try:
            cached = YOLOv8SegONNX(str(SEGMENTATION_MODEL_PATH), use_gpu=use_gpu)
        except Exception as error:
            logger.warning("Could not initialize viewport model (%s)", type(error).__name__)
            return None

        if use_gpu:
            _gpu_seg_session = cached
        else:
            _seg_session = cached
        return cached


def predict_viewport(image: np.ndarray) -> Optional[np.ndarray]:
    global _gpu_seg_session
    from backend.app.config import SEGMENTATION_MODEL_PATH

    if not SEGMENTATION_MODEL_PATH.is_file():
        return None

    with compute.gpu_work_lock:
        if compute.gpu_budget() >= _SEGMENTATION_GPU_BUDGET:
            try:
                session = get_seg_session(use_gpu=True)
                if session is not None:
                    return session.predict(image)
            except Exception as error:
                logger.warning("GPU viewport inference failed, retrying on CPU (%s)", type(error).__name__)
            session = None
        _gpu_seg_session = None
        try:
            session = get_seg_session()
            return session.predict(image) if session is not None else None
        except Exception as error:
            logger.warning("CPU viewport inference failed, using classic contours (%s)", type(error).__name__)
            return None

def detect_medical_roi(image: np.ndarray) -> Optional[Tuple[int, int, int, int]]:
    """
    Isolates the active medical viewport (e.g. ultrasound cone, CT/MR scan circle).
    Returns (x1, y1, x2, y2) in image coordinates enclosing all detected viewports, or None.
    """
    from backend.app.config import VIEWPORT_SEGMENTATION_ENGINE
    if VIEWPORT_SEGMENTATION_ENGINE == "yolov8_seg":
        mask = detect_medical_roi_mask(image)
        if mask is not None and np.any(mask > 0):
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if contours:
                min_x, min_y = mask.shape[1], mask.shape[0]
                max_x, max_y = 0, 0
                for contour in contours:
                    x, y, w, h = cv2.boundingRect(contour)
                    min_x = min(min_x, x)
                    min_y = min(min_y, y)
                    max_x = max(max_x, x + w)
                    max_y = max(max_y, y + h)
                return (min_x, min_y, max_x, max_y)

    # Classic contour-based path
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 and image.shape[2] == 3 else image.copy()
    _, binary = cv2.threshold(gray, 15, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
    opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(opened, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
        
    total_area = gray.shape[0] * gray.shape[1]
    valid_contours = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area >= (0.05 * total_area):
            valid_contours.append(contour)
            
    if not valid_contours:
        return None
        
    min_x, min_y = gray.shape[1], gray.shape[0]
    max_x, max_y = 0, 0
    for contour in valid_contours:
        x, y, w, h = cv2.boundingRect(contour)
        min_x = min(min_x, x)
        min_y = min(min_y, y)
        max_x = max(max_x, x + w)
        max_y = max(max_y, y + h)
        
    return (min_x, min_y, max_x, max_y)

def detect_medical_roi_mask(image: np.ndarray) -> Optional[np.ndarray]:
    """
    Isolates the active medical viewport (e.g. ultrasound cone, CT/MR scan circle).
    Returns a precise binary filled contour mask where viewport pixels are 255 and background/corners are 0.
    """
    from backend.app.config import VIEWPORT_SEGMENTATION_ENGINE
    
    if VIEWPORT_SEGMENTATION_ENGINE == "yolov8_seg":
        mask = predict_viewport(image)
        if mask is not None:
            dilation_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
            return cv2.dilate(mask, dilation_kernel, iterations=1)

    # Classic contour-based path
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 and image.shape[2] == 3 else image.copy()
    _, binary = cv2.threshold(gray, 15, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (15, 15))
    closed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)
    opened = cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel)
    contours, _ = cv2.findContours(opened, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
        
    total_area = gray.shape[0] * gray.shape[1]
    valid_contours = []
    for contour in contours:
        area = cv2.contourArea(contour)
        if area >= (0.05 * total_area):
            valid_contours.append(contour)
            
    if not valid_contours:
        return None
        
    mask = np.zeros_like(opened)
    cv2.drawContours(mask, valid_contours, -1, 255, -1)
    
    dilation_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    dilated_mask = cv2.dilate(mask, dilation_kernel, iterations=1)
    return dilated_mask
