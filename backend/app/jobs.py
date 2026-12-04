import hashlib
import io
import json
import zipfile

import yaml
import logging
import threading
import cv2
import numpy as np
from pydicom import FileMetaDataset, dcmread, dcmwrite
from pydicom.datadict import tag_for_keyword
from pydicom.pixels import apply_color_lut, apply_modality_lut, apply_voi_lut
from pydicom.uid import ExplicitVRLittleEndian, generate_uid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, Any, List, Optional, Tuple

from backend.app.config import PROFILES_DIR, EXPORTS_DIR
from backend.app.storage import db
from backend.app.orthanc_client import OrthancClient, failure_category
from backend.app.masker.payload_builder import build_mask_payload
from backend.app.ocr import preprocess, reader, rules, regions

logger = logging.getLogger(__name__)

def resolve_new_id(client: OrthancClient, result: Any, expected_type: str, original_id: Optional[str] = None) -> Optional[str]:
    if not isinstance(result, dict):
        return None
    res_type = result.get("Type")
    res_id = result.get("ID")
    path = result.get("Path") or result.get("Uri")
    if not res_id:
        return None

    # Detect if res_id is actually a Patient ID even if Type is reported as Study
    is_actually_patient = False
    try:
        client._request("GET", f"/patients/{res_id}")
        is_actually_patient = True
    except Exception:
        pass

    if is_actually_patient:
        res_type = "Patient"
        logger.info(f"Detected that {res_id} is ACTUALLY a Patient ID (Type in result was {result.get('Type')})")

    if not res_type and isinstance(path, str):
        if "/patients/" in path:
            res_type = "Patient"
        elif "/studies/" in path:
            res_type = "Study"
        elif "/series/" in path:
            res_type = "Series"
        elif "/instances/" in path:
            res_type = "Instance"
            
    if res_type == expected_type:
        return res_id
    
    # If we expected a Study but got a Patient (e.g. from study anonymization)
    if expected_type == "Study" and res_type == "Patient":
        try:
            studies = client._request("GET", f"/patients/{res_id}/studies")
            
            # If we have original_id, find the anonymized study that maps to it
            if original_id and studies:
                try:
                    orig_instances = client.get_study_instances(original_id)
                    orig_inst_ids = {inst["ID"] if isinstance(inst, dict) else inst for inst in orig_instances}
                    
                    for study in studies:
                        study_id = study.get("ID") if isinstance(study, dict) else study
                        study_instances = client.get_study_instances(study_id)
                        if study_instances:
                            first_inst = study_instances[0]
                            first_inst_id = first_inst.get("ID") if isinstance(first_inst, dict) else first_inst
                            inst_details = client.get_instance(first_inst_id)
                            anon_from = inst_details.get("AnonymizedFrom")
                            if anon_from in orig_inst_ids:
                                logger.info(f"Match found: Study {study_id} is the anonymized study for original {original_id}")
                                return study_id
                except Exception as match_err:
                    logger.warning("Error matching an anonymized study (%s)", failure_category(match_err))
            
            if studies and len(studies) > 0:
                first_study = studies[0]
                if isinstance(first_study, dict):
                    return first_study.get("ID")
                return first_study
        except Exception as e:
            logger.error("Failed to resolve a study from its patient resource (%s)", failure_category(e))
            
    # If we expected a Series but got a Patient or Study
    elif expected_type == "Series" and res_type in ("Patient", "Study"):
        try:
            if res_type == "Patient":
                studies = client._request("GET", f"/patients/{res_id}/studies")
                if studies and len(studies) > 0:
                    res_type = "Study"
                    res_id = studies[0].get("ID") if isinstance(studies[0], dict) else studies[0]
            if res_type == "Study" and res_id:
                series = client._request("GET", f"/studies/{res_id}/series")
                if series and len(series) > 0:
                    first_series = series[0]
                    if isinstance(first_series, dict):
                        return first_series.get("ID")
                    return first_series
        except Exception as e:
            logger.error("Failed to resolve a series (%s)", failure_category(e))
            
    return res_id

def resolve_instances_for_resource(client: OrthancClient, resource_id: str) -> List[Dict[str, Any]]:
    """
    Resolves Orthanc Patient/Study/Series/Instance IDs to concrete instances.
    Pixels Masker anonymize can return a Patient ID even when the requested input
    was a Study; validation must not assume the returned resource level.
    """
    def resolve_patient_instances(rid):
        studies = client._request("GET", f"/patients/{rid}/studies")
        instances = []
        for study in studies:
            study_id = study.get("ID") if isinstance(study, dict) else study
            instances.extend(client.get_study_instances(study_id))
        return instances

    resolvers = (
        resolve_patient_instances,
        lambda rid: client.get_study_instances(rid),
        lambda rid: client.get_series_instances(rid),
        lambda rid: [client.get_instance(rid)],
    )
    errors = []
    for resolver in resolvers:
        try:
            instances = resolver(resource_id)
            if instances:
                return instances
        except Exception as exc:
            errors.append(failure_category(exc))
    raise RuntimeError(f"Unable to resolve Orthanc resource to instances: {' | '.join(errors)}")


def load_profile(profile_name: str) -> Dict[str, Any]:
    profile_path = PROFILES_DIR / f"{profile_name}.yaml"
    if not profile_path.exists():
        raise FileNotFoundError(f"Profile file not found: {profile_path}")
    with open(profile_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)

def run_job_background(job_id: str):
    """
    Spawns a background thread to process the masking job.
    """
    thread = threading.Thread(target=process_job, args=(job_id,))
    thread.daemon = True
    thread.start()

def get_fixed_zone_regions(width: int, height: int, profile: Dict[str, Any]) -> List[Dict[str, Any]]:
    """
    Phase 1 Fallback: Generates regions based solely on fixed coordinate margins.
    """
    zones = profile.get("zones", {})
    top_ratio = zones.get("top_band_ratio", 0.0)
    bottom_ratio = zones.get("bottom_band_ratio", 0.0)
    left_ratio = zones.get("left_band_ratio", 0.0)
    right_ratio = zones.get("right_band_ratio", 0.0)
    
    regions_list = []
    if top_ratio > 0:
        regions_list.append({
            "origin_x": 0,
            "origin_y": 0,
            "end_x": width,
            "end_y": int(height * top_ratio),
            "reason": "fixed-zone-top",
            "text": None,
            "confidence": 1.0
        })
    if bottom_ratio > 0:
        regions_list.append({
            "origin_x": 0,
            "origin_y": int(height * (1.0 - bottom_ratio)),
            "end_x": width,
            "end_y": height,
            "reason": "fixed-zone-bottom",
            "text": None,
            "confidence": 1.0
        })
    if left_ratio > 0:
        regions_list.append({
            "origin_x": 0,
            "origin_y": 0,
            "end_x": int(width * left_ratio),
            "end_y": height,
            "reason": "fixed-zone-left",
            "text": None,
            "confidence": 1.0
        })
    if right_ratio > 0:
        regions_list.append({
            "origin_x": int(width * (1.0 - right_ratio)),
            "origin_y": 0,
            "end_x": width,
            "end_y": height,
            "reason": "fixed-zone-right",
            "text": None,
            "confidence": 1.0
        })
    return regions_list

def get_box_overlap_ratio(box_a: Tuple[int, int, int, int], box_b: Tuple[int, int, int, int]) -> float:
    """
    Computes the intersection-over-box ratio of box_a (the OCR region) and box_b (the medical ROI).
    """
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    
    if x2 <= x1 or y2 <= y1:
        return 0.0
        
    intersection_area = (x2 - x1) * (y2 - y1)
    box_a_area = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    
    if box_a_area <= 0:
        return 0.0
        
    return intersection_area / box_a_area

def clip_region_to_medical_roi(
    region: Dict[str, Any],
    medical_roi_mask_dicom: np.ndarray,
    roi_overlap_threshold: float
) -> Optional[Dict[str, Any]]:
    """
    Clips a de-identification region against the medical ROI mask to ensure exactly 0% overlap
    with the active viewport, or discards it if overlap exceeds the threshold.
    """
    height, width = medical_roi_mask_dicom.shape[:2]
    x1 = int(max(0, min(region["origin_x"], width - 1)))
    y1 = int(max(0, min(region["origin_y"], height - 1)))
    x2 = int(max(0, min(region["end_x"], width)))
    y2 = int(max(0, min(region["end_y"], height)))
    
    if x2 <= x1 or y2 <= y1:
        return None
        
    box_region = medical_roi_mask_dicom[y1:y2, x1:x2]
    overlap_pixels = np.sum(box_region == 255)
    total_pixels = (x2 - x1) * (y2 - y1)
    overlap = overlap_pixels / total_pixels if total_pixels > 0 else 0.0
    
    if overlap >= roi_overlap_threshold:
        logger.info(f"Smart ROI Protection: Discarding region '{region.get('text')}' (overlap={overlap:.2%} >= {roi_overlap_threshold:.2%}) inside medical viewport mask")
        return None
        
    if overlap > 0.0:
        logger.info(f"Smart ROI Protection: Region '{region.get('text')}' partially overlaps medical viewport (overlap={overlap:.2%}). Clipping to boundary.")
        # Perform 4-way shrink to find largest sub-rectangle with 0 overlap
        best_x1, best_y1, best_x2, best_y2 = x1, y1, x2, y2
        best_area = 0
        
        # 1. Shrink from right
        shrink_x2 = x2
        for col in range(x1, x2):
            if np.any(medical_roi_mask_dicom[y1:y2, col] == 255):
                shrink_x2 = col
                break
        area = (shrink_x2 - x1) * (y2 - y1)
        if area > best_area:
            best_x1, best_y1, best_x2, best_y2 = x1, y1, shrink_x2, y2
            best_area = area
            
        # 2. Shrink from bottom
        shrink_y2 = y2
        for row in range(y1, y2):
            if np.any(medical_roi_mask_dicom[row, x1:x2] == 255):
                shrink_y2 = row
                break
        area = (x2 - x1) * (shrink_y2 - y1)
        if area > best_area:
            best_x1, best_y1, best_x2, best_y2 = x1, y1, x2, shrink_y2
            best_area = area
            
        # 3. Shrink from left
        shrink_x1 = x1
        for col in range(x2 - 1, x1 - 1, -1):
            if np.any(medical_roi_mask_dicom[y1:y2, col] == 255):
                shrink_x1 = col + 1
                break
        area = (x2 - shrink_x1) * (y2 - y1)
        if area > best_area:
            best_x1, best_y1, best_x2, best_y2 = shrink_x1, y1, x2, y2
            best_area = area
            
        # 4. Shrink from top
        shrink_y1 = y1
        for row in range(y2 - 1, y1 - 1, -1):
            if np.any(medical_roi_mask_dicom[row, x1:x2] == 255):
                shrink_y1 = row + 1
                break
        area = (x2 - x1) * (y2 - shrink_y1)
        if area > best_area:
            best_x1, best_y1, best_x2, best_y2 = x1, shrink_y1, x2, y2
            best_area = area
            
        if best_area <= 0:
            logger.info(f"Smart ROI Protection: Region '{region.get('text')}' clipped to empty. Discarding.")
            return None
            
        region_copy = dict(region)
        region_copy["origin_x"] = best_x1
        region_copy["origin_y"] = best_y1
        region_copy["end_x"] = best_x2
        region_copy["end_y"] = best_y2
        return region_copy
        
    return region

def protect_medical_viewport(
    mask_regions: List[Dict[str, Any]],
    image: np.ndarray,
    width: int,
    height: int,
    ocr_config: Dict[str, Any],
) -> List[Dict[str, Any]]:
    roi_mask = preprocess.detect_medical_roi_mask(image)
    if roi_mask is None:
        return mask_regions

    roi_mask = cv2.resize(roi_mask, (width, height), interpolation=cv2.INTER_NEAREST)
    threshold = ocr_config.get("roi_overlap_threshold", 0.20)
    clipped_regions = []
    for region in mask_regions:
        clipped = clip_region_to_medical_roi(region, roi_mask, threshold)
        if clipped:
            clipped_regions.append(clipped)
    return clipped_regions


def detect_ocr_mask_regions(
    client: OrthancClient,
    instance_id: str,
    tags: Dict[str, Any],
    profile: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """
    Phase 2: Dynamic OCR-assisted detection. Maps text regions to DICOM coordinates,
    applies rules and merges close bounding boxes.
    """
    try:
        width = int(tags.get("Columns", 1024))
        height = int(tags.get("Rows", 1024))
    except Exception:
        width = 1024
        height = 1024
        
    # 1. Fetch preview PNG bytes from Orthanc
    img_bytes = client.get_instance_preview(instance_id)
    
    # 2. Decode using OpenCV
    img = preprocess.bytes_to_numpy_image(img_bytes)
    preview_h, preview_w = img.shape[:2]

    # 3. Get EasyOCR reader
    ocr_cfg = profile.get("ocr", {})
    langs = ocr_cfg.get("languages", ["en", "tr"])
    gpu = ocr_cfg.get("gpu", False)
    zones = profile.get("zones", {})
    top_ratio = zones.get("top_band_ratio", 0.0)
    bottom_ratio = zones.get("bottom_band_ratio", 0.0)
    left_ratio = zones.get("left_band_ratio", 0.0)
    right_ratio = zones.get("right_band_ratio", 0.0)
    margin_px = ocr_cfg.get("margin_px", 8)
    
    # 4. Run inference across preprocessing variants. The primary path is kept
    # cheap; an expensive fallback can run only when it finds no maskable text.
    def run_ocr_phase(phase: str) -> List[Dict[str, Any]]:
        phase_detections = []
        variants = preprocess.build_ocr_variants(img, ocr_cfg, phase=phase)
        logger.info(f"OCR phase={phase} instance={instance_id} variants={[v['name'] for v in variants]}")
        for variant in variants:
            variant_img = variant["image"]
            variant_h, variant_w = variant_img.shape[:2]
            scale_x, scale_y = preprocess.get_scale_factors(width, height, variant_w, variant_h)
            for det in reader.detect_text_adaptive(variant_img, langs, allow_gpu=gpu, ocr_config=ocr_cfg):
                det["variant"] = variant["name"]
                det["scale_x"] = scale_x
                det["scale_y"] = scale_y
                det["image_w"] = variant_w
                det["image_h"] = variant_h
                phase_detections.append(det)
        return phase_detections

    detections = run_ocr_phase("primary")
    
    # 5. Evaluate zones and text matching rules
    def detections_to_regions(detection_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        raw_regions = []
        for det in detection_items:
            bbox = det["bbox"]
            text = det["text"]
            if rules.is_measurement_label(text):
                continue
            confidence = det["confidence"]
            det_w = det.get("image_w", preview_w)
            det_h = det.get("image_h", preview_h)
            
            # Calculate bounding box bounds in preview space
            xs = [pt[0] for pt in bbox]
            ys = [pt[1] for pt in bbox]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            
            # Skip small boxes
            box_h = max_y - min_y
            if box_h < ocr_cfg.get("min_box_height_px", 8):
                continue
                
            # Centroid (relative to preview size)
            cx = (min_x + max_x) / 2.0
            cy = (min_y + max_y) / 2.0
            
            is_top = (cy <= det_h * top_ratio) if top_ratio > 0 else False
            is_bottom = (cy >= det_h * (1.0 - bottom_ratio)) if bottom_ratio > 0 else False
            is_left = (cx <= det_w * left_ratio) if left_ratio > 0 else False
            is_right = (cx >= det_w * (1.0 - right_ratio)) if right_ratio > 0 else False
            is_peripheral = is_top or is_bottom or is_left or is_right
            
            is_device, device_reason = rules.is_device_text(text, profile)

            # Skip low confidence unless this is a known device/scanner label.
            min_confidence = ocr_cfg.get("confidence_threshold", 0.45)
            device_min_confidence = ocr_cfg.get("device_confidence_threshold", 0.20)
            if confidence < min_confidence and not (is_peripheral and is_device and confidence >= device_min_confidence):
                continue
                
            should_mask = False
            reason = None
            
            if is_peripheral:
                # Peripheral: mask any text found
                should_mask = True
                is_sens, sens_reason = rules.should_mask_text(text, max(confidence, min_confidence), tags, profile)
                reason = f"peripheral-zone:{sens_reason}" if is_sens else "peripheral-zone"
                if is_device:
                    reason = f"peripheral-zone:{device_reason}"
            else:
                # Center: mask only if text matches rules
                is_sens, sens_reason = rules.should_mask_text(text, confidence, tags, profile)
                if is_sens:
                    should_mask = True
                    reason = f"center-zone:{sens_reason}"
                    
            if should_mask:
                # Scale coordinates back to DICOM space, add margins, clamp
                dicom_region = regions.bbox_to_region(
                    bbox=bbox,
                    scale_x=det.get("scale_x", width / max(det_w, 1)),
                    scale_y=det.get("scale_y", height / max(det_h, 1)),
                    margin_px=ocr_cfg.get("device_margin_px", 28) if is_device else margin_px,
                    dicom_width=width,
                    dicom_height=height
                )
                
                raw_regions.append({
                    "origin_x": dicom_region["origin_x"],
                    "origin_y": dicom_region["origin_y"],
                    "end_x": dicom_region["end_x"],
                    "end_y": dicom_region["end_y"],
                    "text": text,
                    "confidence": confidence,
                    "reason": f"{reason};variant={det.get('variant', 'default')}"
                })
        return raw_regions

    raw_regions = detections_to_regions(detections)
    if not raw_regions and ocr_cfg.get("expensive_fallback_enabled", True):
        fallback_detections = run_ocr_phase("fallback")
        raw_regions = detections_to_regions(fallback_detections)
        detections.extend(fallback_detections)

    merged_regions = merge_detected_regions(raw_regions, width, height, profile)
    
    if merged_regions and ocr_cfg.get("roi_protection", True):
        try:
            return protect_medical_viewport(merged_regions, img, width, height, ocr_cfg)
        except Exception as roi_err:
            logger.error("Viewport protection failed for %s (%s)", instance_id, failure_category(roi_err))
        
    return merged_regions

def merge_detected_regions(
    raw_regions: List[Dict[str, Any]],
    width: int,
    height: int,
    profile: Dict[str, Any]
) -> List[Dict[str, Any]]:
    if not raw_regions:
        return []

    ocr_cfg = profile.get("ocr", {})
    merge_dist = max(
        profile.get("mask", {}).get("merge_distance_px", 6),
        ocr_cfg.get("device_merge_distance_px", 18)
    )
    rects = [{"origin_x": r["origin_x"], "origin_y": r["origin_y"], "end_x": r["end_x"], "end_y": r["end_y"]} for r in raw_regions]
    merged_rects = regions.merge_and_clamp_regions(rects, merge_dist, width, height)
    
    # Associate original reasons/texts with merged boxes
    final_regions = []
    for m_rect in merged_rects:
        overlapping_texts = []
        overlapping_reasons = []
        highest_conf = 0.0
        
        for r in raw_regions:
            overlap_x = min(m_rect["end_x"], r["end_x"]) >= max(m_rect["origin_x"], r["origin_x"])
            overlap_y = min(m_rect["end_y"], r["end_y"]) >= max(m_rect["origin_y"], r["origin_y"])
            if overlap_x and overlap_y:
                overlapping_texts.append(r["text"])
                overlapping_reasons.append(r["reason"])
                highest_conf = max(highest_conf, r["confidence"])
                
        final_regions.append({
            "origin_x": m_rect["origin_x"],
            "origin_y": m_rect["origin_y"],
            "end_x": m_rect["end_x"],
            "end_y": m_rect["end_y"],
            "text": ", ".join(overlapping_texts) if overlapping_texts else None,
            "confidence": highest_conf if highest_conf > 0 else 1.0,
            "reason": "|".join(set(overlapping_reasons)) if overlapping_reasons else "merged-region"
        })
        
    return final_regions

def select_sample_indices(total: int, max_samples: int = 2) -> List[int]:
    """
    Selects representative slice indices with a small, bounded sample count.
    For two samples, first + middle gives a useful baseline without paying for
    first/middle/last on every series.
    """
    if total <= 0 or max_samples <= 0:
        return []
    if total == 1 or max_samples == 1:
        return [0]
    candidates = [0, total // 2, total - 1]
    selected = []
    for idx in candidates:
        if idx not in selected and idx < total:
            selected.append(idx)
        if len(selected) >= max_samples:
            break
    return selected

class OutputIntegrityError(RuntimeError):
    """Orthanc no longer has the exact DICOM bytes recorded for this output."""


def read_validated_instance(client: OrthancClient, instance_id: str, digest: str) -> bytes:
    try:
        raw = client.get_instance_file(instance_id)
    except Exception:
        raise OutputIntegrityError("A validated output is unavailable in Orthanc.") from None
    if hashlib.sha256(raw).hexdigest() != digest:
        raise OutputIntegrityError("A validated output has changed in Orthanc.")
    return raw


def render_derived_image(dicom) -> np.ndarray:
    pixels = dicom.pixel_array
    if dicom.PhotometricInterpretation == "PALETTE COLOR":
        pixels = apply_color_lut(pixels, dicom)
    if pixels.ndim == 3:
        if pixels.dtype != np.uint8:
            pixels = cv2.normalize(pixels, None, 0, 255, cv2.NORM_MINMAX, dtype=cv2.CV_8U)
        return cv2.cvtColor(pixels, cv2.COLOR_RGB2BGR)

    pixels = apply_voi_lut(apply_modality_lut(pixels, dicom), dicom)
    pixels = cv2.normalize(pixels.astype(np.float64), None, 0, 255, cv2.NORM_MINMAX, dtype=cv2.CV_8U)
    if dicom.PhotometricInterpretation == "MONOCHROME1":
        pixels = cv2.bitwise_not(pixels)
    return pixels


def verify_masked_resource(
    client: OrthancClient,
    instances: Dict[str, str],
    profile: Dict[str, Any],
) -> Tuple[bool, List[str]]:
    """Rerun OCR on every derived instance that can leave the job."""
    try:
        sensitive_findings = []
        ocr_cfg = profile.get("ocr", {})
        langs = ocr_cfg.get("languages", ["en", "tr"])
        gpu = ocr_cfg.get("gpu", False)

        zones = profile.get("zones", {})
        top_ratio = zones.get("top_band_ratio", 0.0)
        bottom_ratio = zones.get("bottom_band_ratio", 0.0)
        left_ratio = zones.get("left_band_ratio", 0.0)
        right_ratio = zones.get("right_band_ratio", 0.0)

        for inst_id, digest in instances.items():
            dicom = dcmread(io.BytesIO(read_validated_instance(client, inst_id, digest)))
            tags = {element.keyword: str(element.value) for element in dicom
                    if element.keyword and element.VR in ("PN", "SH", "LO", "DA")}
            img = render_derived_image(dicom)
            preview_h, preview_w = img.shape[:2]
            
            pre_img = preprocess.preprocess_for_ocr(img, apply_clahe=False)
            detections = reader.detect_text_adaptive(pre_img, langs, allow_gpu=gpu)
            
            for det in detections:
                text = det["text"]
                if rules.is_measurement_label(text):
                    continue
                confidence = det["confidence"]
                
                min_confidence = ocr_cfg.get("confidence_threshold", 0.45)
                if confidence < min_confidence:
                    continue
                    
                xs = [pt[0] for pt in det["bbox"]]
                ys = [pt[1] for pt in det["bbox"]]
                min_x, max_x = min(xs), max(xs)
                min_y, max_y = min(ys), max(ys)
                
                cx = (min_x + max_x) / 2.0
                cy = (min_y + max_y) / 2.0
                
                is_top = (cy <= preview_h * top_ratio) if top_ratio > 0 else False
                is_bottom = (cy >= preview_h * (1.0 - bottom_ratio)) if bottom_ratio > 0 else False
                is_left = (cx <= preview_w * left_ratio) if left_ratio > 0 else False
                is_right = (cx >= preview_w * (1.0 - right_ratio)) if right_ratio > 0 else False
                is_peripheral = is_top or is_bottom or is_left or is_right
                
                should_mask = False
                if is_peripheral:
                    should_mask = True
                else:
                    is_sens, _ = rules.should_mask_text(text, confidence, tags, profile)
                    if is_sens:
                        should_mask = True
                        
                if should_mask:
                    sensitive_findings.append(
                        f"Potential residual text in instance {inst_id}, "
                        f"pixel box ({min_x:g}, {min_y:g}) to ({max_x:g}, {max_y:g}), "
                        f"confidence {confidence:.2f}."
                    )
                    
        return len(sensitive_findings) == 0, sensitive_findings
        
    except Exception as error:
        logger.error("Post-masking validation failed (%s)", failure_category(error))
        return False, ["Post-masking validation could not be completed."]

def apply_pixel_masking_to_resource(
    client: OrthancClient,
    res_id: str,
    resource_type: str,
    source_instances: Dict[str, str],
    res_dets: Dict[str, List[Dict[str, Any]]],
    profile: Dict[str, Any],
    metadata_conf: Dict[str, Any],
    use_anonymize: bool,
) -> Tuple[str, Dict[str, str]]:
    """Anonymize and mask each source instance before uploading its derived copy."""
    if not source_instances or not set(res_dets).issubset(source_instances):
        raise ValueError("The masking selection does not match the source instances.")
    if not use_anonymize:
        raise ValueError("Derived output requires the DICOM anonymization route.")

    study_uid = generate_uid()
    series_uids = {series_id: generate_uid() for series_id in set(source_instances.values())}
    output_resource_id = None
    output_instances = {}
    removed_tags = {tag_for_keyword(name) for name in metadata_conf.get("remove", [])}
    removed_tags.update(tag_for_keyword(name) for name in (
        "RequestingPhysician", "RequestingService", "OtherPatientIDs", "OtherPatientNames",
        "OtherPatientIDsSequence", "IssuerOfPatientID", "PatientComments", "ImageComments",
    ))
    nested_identity_tags = {tag_for_keyword(name) for name in ("PatientID", "PatientName")}

    def clean_metadata(dataset, element):
        tag = element.tag
        if tag in removed_tags or 0x6000 <= tag.group <= 0x601F:
            del dataset[tag]
        elif dataset is not dicom and tag in nested_identity_tags:
            del dataset[tag]

    try:
        for source_id, series_id in source_instances.items():
            payload = build_mask_payload(
                detections_by_instance={source_id: res_dets.get(source_id, [])},
                profile_metadata=metadata_conf,
                default_mask_type=profile.get("mask", {}).get("default_type", "Fill"),
                default_fill_value=profile.get("mask", {}).get("fill_value", 0),
                keep_source=True,
            )
            # The instance route is already scoped to this source. Orthanc can change
            # its identifiers before matching any optional region target filters.
            for region in payload["MaskPixelData"]["Regions"]:
                region.pop("TargetInstances", None)
            payload["Transcode"] = str(ExplicitVRLittleEndian)
            masked_bytes = client.modify_instance(source_id, payload, anonymize=True)
            dicom = dcmread(io.BytesIO(masked_bytes))
            dicom.remove_private_tags()
            dicom.walk(clean_metadata)
            dicom.StudyInstanceUID = study_uid
            dicom.SeriesInstanceUID = series_uids[series_id]
            dicom.SOPInstanceUID = generate_uid()
            dicom.file_meta = FileMetaDataset()
            dicom.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
            dicom.file_meta.MediaStorageSOPClassUID = dicom.SOPClassUID
            dicom.file_meta.MediaStorageSOPInstanceUID = dicom.SOPInstanceUID
            dicom.preamble = bytes(128)
            dicom.PatientIdentityRemoved = "YES"
            out = io.BytesIO()
            dcmwrite(out, dicom, enforce_file_format=True)
            derived = out.getvalue()
            upload = client.upload_dicom(derived)
            instance_id = upload.get("ID")
            if (
                upload.get("Status") != "Success" or not instance_id
                or instance_id in source_instances or instance_id in output_instances
            ):
                raise RuntimeError("Orthanc did not store a distinct derived instance.")
            output_instances[instance_id] = hashlib.sha256(derived).hexdigest()
            parent_key = {"study": "ParentStudy", "bulk-studies": "ParentStudy", "series": "ParentSeries",
                          "instance": "ID"}[resource_type]
            parent_id = upload.get(parent_key)
            if not parent_id or parent_id == res_id or (output_resource_id and parent_id != output_resource_id):
                raise RuntimeError("Orthanc did not confirm a consistent derived resource.")
            output_resource_id = parent_id
    except Exception:
        for instance_id in output_instances:
            try:
                client._request("DELETE", f"/instances/{instance_id}")
            except Exception:
                logger.warning("Could not remove an incomplete derived instance %s", instance_id)
        raise

    return output_resource_id, output_instances


def record_validated_output(
    client, job_id, res_id, output_resource_id, instances, profile, actor,
) -> str:
    if not profile.get("post_validation", {}).get("rerun_ocr", True):
        db.insert_output(job_id, res_id, output_resource_id=output_resource_id, status="validation_failed",
                         error_message="Output validation is disabled for this profile.")
        return "validation_failed"

    clean, issues = verify_masked_resource(client, instances, profile)
    if not clean:
        strict = profile.get("post_validation", {}).get("fail_if_text_remains_in_protected_zones", True)
        status = "validation_failed" if strict else "validation_warning"
        db.insert_output(job_id, res_id, output_resource_id=output_resource_id, status=status,
                         error_message="Derived output did not pass validation.")
        for issue in issues:
            db.log_audit_event(job_id, status, actor, output_resource_id, {"detail": issue})
        return status

    db.insert_output(job_id, res_id, output_resource_id=output_resource_id,
                     status="success", validated_instances=instances)
    return "success"


@contextmanager
def atomic_export_path(destination: Path):
    """Publish a cached export only after the archive has been closed."""
    with TemporaryDirectory(dir=destination.parent, prefix=".export-") as directory:
        temporary = Path(directory) / destination.name
        yield temporary
        temporary.replace(destination)


def validated_export_path(directory: Path, job_id: str, archive_format: str, instances: Dict[str, str]) -> Path:
    # Legacy ZIPs predate validation. Include the exact approved bytes in the cache key.
    instance_key = hashlib.sha256(json.dumps(instances, sort_keys=True).encode("utf-8")).hexdigest()
    return directory / f"{job_id}_validated_{instance_key}_{archive_format}.zip"


def clean_filename(name: str) -> str:
    import re
    if not name:
        return "UNKNOWN"
    cleaned = re.sub(r'[\\/*?:"<>|]', '_', str(name))
    return cleaned.strip()


def write_validated_archive(client, instances, archive_format, destination):
    """Build a ZIP using only bytes that match the DICOM validated for the job."""
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        names = set()
        for instance_id, digest in instances.items():
            raw = read_validated_instance(client, instance_id, digest)
            if archive_format == "dicom":
                archive.writestr(f"{instance_id}.dcm", raw)
                continue

            dicom = dcmread(io.BytesIO(raw))
            pat_id = clean_filename(dicom.get("PatientID", "UNKNOWN_PATIENT"))
            pat_name = clean_filename(dicom.get("PatientName", "UNKNOWN_NAME"))
            study_date = clean_filename(dicom.get("StudyDate", "00000000"))
            study_desc = clean_filename(dicom.get("StudyDescription", "UNKNOWN_STUDY"))
            series_num = clean_filename(dicom.get("SeriesNumber", "0"))
            modality = clean_filename(dicom.get("Modality", "UNKNOWN_MODALITY"))
            inst_num = clean_filename(dicom.get("InstanceNumber", f"inst_{instance_id}"))

            encoded, jpeg = cv2.imencode(".jpg", render_derived_image(dicom), [cv2.IMWRITE_JPEG_QUALITY, 95])
            if not encoded:
                raise ValueError("Could not encode a JPEG for a validated DICOM instance.")

            folder = f"{pat_id}_{pat_name}/{study_date}_{study_desc}/{series_num}_{modality}"
            name = f"{folder}/{inst_num}.jpg"
            if name in names:
                name = f"{folder}/{inst_num}_{instance_id}.jpg"
            names.add(name)
            archive.writestr(name, jpeg.tobytes())


def pre_generate_exports(job_id: str):
    instances = db.get_validated_output_instances(job_id)
    if not instances:
        return

    for archive_format in ("dicom", "jpeg"):
        try:
            EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
            destination = validated_export_path(EXPORTS_DIR, job_id, archive_format, instances)
            with atomic_export_path(destination) as temporary:
                write_validated_archive(OrthancClient(), instances, archive_format, temporary)
        except Exception as error:
            logger.error("Could not pre-generate %s ZIP for job %s (%s)", archive_format, job_id, type(error).__name__)


def cleanup_duplicate_jobs(current_job_id: str):
    """
    Finds and deletes any older completed/failed jobs that targeted the exact same resource(s),
    ensuring only the latest job's records and exports exist.
    """
    logger.info(f"Checking for duplicate jobs to clean up for current job {current_job_id}...")
    current_job = db.get_job_record(current_job_id)
    if not current_job:
        return
        
    current_res_type = current_job.get("resource_type")
    current_res_ids = sorted(current_job.get("resource_ids", []))
    
    if not current_res_ids:
        return
        
    all_jobs = db.get_all_jobs()
    for job in all_jobs:
        job_id = job["id"]
        if job_id == current_job_id:
            continue
            
        # Check if it targets the exact same resource_type and resource_ids
        if job.get("resource_type") == current_res_type and sorted(job.get("resource_ids", [])) == current_res_ids:
            logger.info(f"Duplicate job identified: {job_id}. Purging old job to keep database and disk clean.")
            
            # 1. Delete export ZIPs from exports directory
            for archive_format in ("dicom", "jpeg"):
                legacy_archive = EXPORTS_DIR / f"{job_id}_{archive_format}.zip"
                validated_archives = EXPORTS_DIR.glob(f"{job_id}_validated_*_{archive_format}.zip")
                for file_path in (legacy_archive, *validated_archives):
                    try:
                        file_path.unlink(missing_ok=True)
                    except OSError as error:
                        logger.error("Failed to delete an export for job %s (%s)", job_id, failure_category(error))
                        
            # 2. Delete database records in sqlite
            try:
                db.delete_job_records(job_id)
                logger.info(f"Deleted database records for duplicate job {job_id}")
            except Exception as error:
                logger.error("Failed to delete duplicate job %s (%s)", job_id, failure_category(error))


class UnsupportedImageError(ValueError):
    """The DICOM object cannot enter the single-frame masking pipeline."""


def get_single_frame_tags(client: OrthancClient, instance_id: str) -> Dict[str, Any]:
    tags = client.get_instance_tags(instance_id)
    try:
        frames = int(tags.get("NumberOfFrames", 1))
    except (TypeError, ValueError):
        raise UnsupportedImageError("The DICOM frame count is invalid.") from None
    if frames < 1:
        raise UnsupportedImageError("The DICOM frame count is invalid.")
    if frames > 1:
        raise UnsupportedImageError(
            "Masking and export require single-frame DICOM. "
            "The selection contains a multi-frame image."
        )
    try:
        has_pixel_matrix = int(tags["Rows"]) > 0 and int(tags["Columns"]) > 0
    except (KeyError, TypeError, ValueError):
        has_pixel_matrix = False
    if not has_pixel_matrix:
        raise UnsupportedImageError(
            "Masking and export require image pixels. "
            "The selection contains a non-image DICOM object or invalid image dimensions."
        )
    return tags


def process_job(job_id: str):
    logger.info(f"Starting job processing for job_id: {job_id}")
    client = OrthancClient()
    
    # 1. Fetch job record
    job = db.get_job_record(job_id)
    if not job:
        logger.error(f"Job {job_id} not found in database.")
        return
        
    try:
        profile = load_profile(job["profile"])
        
        resource_type = job["resource_type"]
        resource_ids = job["resource_ids"]
        
        all_instances = []  # details: {"id", "study_id", "series_id"}
        
        for res_id in resource_ids:
            try:
                if resource_type in ("study", "bulk-studies"):
                    study_instances = client.get_study_instances(res_id)
                    for inst in study_instances:
                        all_instances.append({
                            "id": inst["ID"],
                            "study_id": res_id,
                            "series_id": inst["ParentSeries"]
                        })
                elif resource_type == "series":
                    series_instances = client.get_series_instances(res_id)
                    series_details = client.get_series(res_id)
                    for inst in series_instances:
                        all_instances.append({
                            "id": inst["ID"],
                            "study_id": series_details["ParentStudy"],
                            "series_id": res_id
                        })
                elif resource_type == "instance":
                    inst_details = client.get_instance(res_id)
                    series_details = client.get_series(inst_details["ParentSeries"])
                    all_instances.append({
                        "id": res_id,
                        "study_id": series_details["ParentStudy"],
                        "series_id": inst_details["ParentSeries"]
                    })
            except Exception as error:
                logger.error("Failed to resolve instances for job %s (%s)", job_id, failure_category(error))
                db.insert_output(job_id, res_id, status="failed", error_message="Could not resolve source instances.")
                
        total_instances = len(all_instances)
        db.start_job_record(job_id, total_instances)
        
        if total_instances == 0:
            db.complete_job_record(job_id, status="failed", error_message="No instances resolved for processing.")
            return

        # Check every member before processing. A study/series output includes
        # members even when OCR produces no regions for those images.
        tags_by_instance = {
            instance["id"]: get_single_frame_tags(client, instance["id"])
            for instance in all_instances
        }

        # 2. Generate detections using OCR or fixed fallback
        detections_by_instance = {}
        processed_instances_count = 0
        masked_regions_count = 0
        review_required_count = 0
        failed_instances_count = 0
        
        is_auto = (job["mode"] == "auto")
        approved_status = 1 if is_auto else 0
        ocr_cfg = profile.get("ocr", {})
        logger.info("Detecting masking regions independently on %d instances", total_instances)

        for inst_info in all_instances:
            inst_id = inst_info["id"]
            try:
                tags = tags_by_instance[inst_id]
                width = int(tags["Columns"])
                height = int(tags["Rows"])
                inst_detections = None
                if "ocr" in profile:
                    try:
                        inst_detections = detect_ocr_mask_regions(client, inst_id, tags, profile)
                    except Exception as ocr_err:
                        logger.error("OCR failed for %s, using fixed zones (%s)", inst_id, failure_category(ocr_err))

                if inst_detections is None:
                    inst_detections = get_fixed_zone_regions(width, height, profile)
                    if inst_detections and ocr_cfg.get("roi_protection", True):
                        try:
                            image = preprocess.bytes_to_numpy_image(client.get_instance_preview(inst_id))
                            inst_detections = protect_medical_viewport(inst_detections, image, width, height, ocr_cfg)
                        except Exception as roi_err:
                            logger.error("Viewport protection failed for %s (%s)", inst_id, failure_category(roi_err))

                # Save detections to db
                for det in inst_detections:
                    db.insert_detection(
                        job_id=job_id,
                        instance_id=inst_id,
                        frame_index=0,
                        image_width=width,
                        image_height=height,
                        origin_x=det["origin_x"],
                        origin_y=det["origin_y"],
                        end_x=det["end_x"],
                        end_y=det["end_y"],
                        detected_text=None,
                        confidence=det.get("confidence", 1.0),
                        reason=det["reason"],
                        approved=approved_status,
                        applied=0
                    )
                    masked_regions_count += 1
                    
                if not is_auto and len(inst_detections) > 0:
                    review_required_count += 1
                    
                if is_auto:
                    formatted_dets = []
                    for det in inst_detections:
                        formatted_dets.append({
                            "origin_x": det["origin_x"],
                            "origin_y": det["origin_y"],
                            "end_x": det["end_x"],
                            "end_y": det["end_y"],
                            "image_width": width,
                            "image_height": height,
                            "mask_type": profile.get("mask", {}).get("default_type", "Fill"),
                            "fill_value": profile.get("mask", {}).get("fill_value", 0)
                        })
                    detections_by_instance[inst_id] = formatted_dets
                    
                processed_instances_count += 1
                
            except Exception as error:
                logger.error("Could not process mask regions for %s (%s)", inst_id, failure_category(error))
                failed_instances_count += 1
                
            db.update_job_progress(
                job_id,
                processed_instances=processed_instances_count,
                masked_regions=masked_regions_count,
                failed_instances=failed_instances_count,
                review_required=review_required_count
            )

        # If job mode is review, pause here for operator action
        if job["mode"] == "review" and review_required_count > 0:
            db.complete_job_record(job_id, status="review_required")
            return

        # 3. Apply modification via Orthanc Pixels Masker
        if job["mode"] == "auto" and not job.get("dryRun", False):
            metadata_conf = profile.get("metadata", {})
            use_anonymize = metadata_conf.get("use_anonymize_route", True)
            
            for res_id in resource_ids:
                group_key = "study_id" if resource_type in ("study", "bulk-studies") else "series_id"
                source_instances = {
                    inst["id"]: inst["series_id"] for inst in all_instances
                    if inst["id"] == res_id
                } if resource_type == "instance" else {
                    inst["id"]: inst["series_id"] for inst in all_instances if inst[group_key] == res_id
                }
                if not source_instances:
                    continue
                try:
                    res_dets = {
                        inst_id: detections_by_instance[inst_id] for inst_id in source_instances
                        if inst_id in detections_by_instance
                    }
                    if set(res_dets) != set(source_instances):
                        raise RuntimeError("Not all source instances were processed for masking.")
                    output_id, instances = apply_pixel_masking_to_resource(
                        client=client, res_id=res_id, resource_type=resource_type,
                        source_instances=source_instances, res_dets=res_dets, profile=profile,
                        metadata_conf=metadata_conf, use_anonymize=use_anonymize,
                    )
                    outcome = record_validated_output(
                        client, job_id, res_id, output_id, instances, profile, "system",
                    )
                    if outcome == "validation_failed" and profile.get("post_validation", {}).get("rerun_ocr", True):
                        review_required_count += 1
                except Exception as error:
                    logger.error("Failed to apply masking for job %s (%s)", job_id, failure_category(error))
                    db.insert_output(job_id, res_id, status="failed", error_message="Could not derive masked output.")
                    failed_instances_count += len(source_instances)
                    db.update_job_progress(
                        job_id,
                        processed_instances=processed_instances_count,
                        masked_regions=masked_regions_count,
                        failed_instances=failed_instances_count,
                        review_required=review_required_count,
                    )

        if review_required_count > 0:
            db.complete_job_record(job_id, status="review_required")
        elif job["mode"] == "auto" and not job.get("dryRun", False) and not any(
            output["status"] == "success" and output["error_message"] is None
            for output in db.get_job_outputs(job_id)
        ):
            db.complete_job_record(job_id, status="failed", error_message="No derived output passed validation.")
        else:
            db.complete_job_record(job_id, status="completed")
            # Pre-generate exports and purge duplicates on success!
            try:
                pre_generate_exports(job_id)
            except Exception as error:
                logger.error("Failed to generate exports for job %s (%s)", job_id, failure_category(error))
            try:
                cleanup_duplicate_jobs(job_id)
            except Exception as error:
                logger.error("Failed to clean up duplicate jobs for %s (%s)", job_id, failure_category(error))

        logger.info(f"Finished job processing for job_id: {job_id}")
        
    except UnsupportedImageError as error:
        db.complete_job_record(job_id, status="failed", error_message=str(error))
    except Exception as error:
        logger.error("Failed to process masking job %s (%s)", job_id, failure_category(error))
        db.complete_job_record(job_id, status="failed", error_message="Could not process the masking job.")


def apply_approved_detections(job_id: str):
    """
    Runs after manual review approvals.
    """
    logger.info(f"Applying approved detections for job_id: {job_id}")
    client = OrthancClient()
    
    job = db.get_job_record(job_id)
    if not job:
        logger.error(f"Job {job_id} not found in database.")
        return
        
    try:
        resource_type = job["resource_type"]
        resource_ids = job["resource_ids"]
        all_instances = []
        for res_id in resource_ids:
            if resource_type in ("study", "bulk-studies"):
                instances = client.get_study_instances(res_id)
            elif resource_type == "series":
                instances = client.get_series_instances(res_id)
            elif resource_type == "instance":
                instances = [{"ID": res_id}]
            else:
                continue
            all_instances.extend(
                {"id": inst["ID"], "res_id": res_id, "series_id": inst.get("ParentSeries", res_id)}
                for inst in instances
            )

        # Previously saved reviews must also pass validation, even if all regions were declined.
        for instance in all_instances:
            get_single_frame_tags(client, instance["id"])

        profile = load_profile(job["profile"])
        detections = db.get_job_detections(job_id)
        approved_dets = [d for d in detections if d["approved"] == 1]
        
        detections_by_instance = {}
        detection_ids_by_instance = {}
        for d in approved_dets:
            inst_id = d["instance_id"]
            if inst_id not in detections_by_instance:
                detections_by_instance[inst_id] = []
                detection_ids_by_instance[inst_id] = []
            detection_ids_by_instance[inst_id].append(d["id"])
            detections_by_instance[inst_id].append({
                "origin_x": d["origin_x"],
                "origin_y": d["origin_y"],
                "end_x": d["end_x"],
                "end_y": d["end_y"],
                "image_width": d["image_width"],
                "image_height": d["image_height"],
                "mask_type": profile.get("mask", {}).get("default_type", "Fill"),
                "fill_value": profile.get("mask", {}).get("fill_value", 0)
            })

        metadata_conf = profile.get("metadata", {})
        use_anonymize = metadata_conf.get("use_anonymize_route", True)

        succeeded = False
        blocked = False
        for res_id in resource_ids:
            source_instances = {
                inst["id"]: inst["series_id"] for inst in all_instances if inst["res_id"] == res_id
            }
            res_dets = {
                inst_id: detections_by_instance[inst_id] for inst_id in source_instances
                if inst_id in detections_by_instance
            }
            if not res_dets:
                db.insert_output(job_id, res_id, status="skipped", error_message="No approved regions to mask.")
                continue

            try:
                output_id, instances = apply_pixel_masking_to_resource(
                    client=client, res_id=res_id, resource_type=resource_type,
                    source_instances=source_instances, res_dets=res_dets, profile=profile,
                    metadata_conf=metadata_conf, use_anonymize=use_anonymize,
                )
                outcome = record_validated_output(
                    client, job_id, res_id, output_id, instances, profile, "operator",
                )
                blocked |= outcome != "success"
                if outcome == "success":
                    succeeded = True
                    db.mark_detections_applied(job_id, [
                        det_id for inst_id in res_dets for det_id in detection_ids_by_instance[inst_id]
                    ])
            except Exception as error:
                logger.error("Failed to apply approved masks for job %s (%s)", job_id, failure_category(error))
                db.insert_output(job_id, res_id, status="failed", error_message="Could not derive masked output.")
                blocked = True

        if not succeeded:
            if blocked:
                db.complete_job_record(job_id, status="failed", error_message="No derived output passed validation.")
            else:
                db.complete_job_record(job_id, status="completed", error_message="No approved regions.")
        else:
            db.complete_job_record(job_id, status="completed")
            # Pre-generate exports and purge duplicates on success!
            try:
                pre_generate_exports(job_id)
            except Exception as error:
                logger.error("Failed to generate exports for approved job %s (%s)", job_id, failure_category(error))
            try:
                cleanup_duplicate_jobs(job_id)
            except Exception as error:
                logger.error("Failed to clean up jobs duplicating %s (%s)", job_id, failure_category(error))
            
    except UnsupportedImageError as error:
        db.complete_job_record(job_id, status="failed", error_message=str(error))
    except Exception as error:
        logger.error("Failed to apply approved masks for job %s (%s)", job_id, failure_category(error))
        db.complete_job_record(job_id, status="failed", error_message="Could not apply approved masks for the job.")
