import yaml
import logging
import threading
import cv2
import numpy as np
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Dict, Any, List, Optional, Tuple

from backend.app.config import PROFILES_DIR, EXPORTS_DIR
from backend.app.storage import db
from backend.app.orthanc_client import OrthancClient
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
                    logger.warning(f"Error tracing anonymized study matching: {match_err}")
            
            if studies and len(studies) > 0:
                first_study = studies[0]
                if isinstance(first_study, dict):
                    return first_study.get("ID")
                return first_study
        except Exception as e:
            logger.error(f"Failed to resolve study from patient {res_id}: {e}")
            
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
            logger.error(f"Failed to resolve series from {res_type} {res_id}: {e}")
            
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
            errors.append(str(exc))
    raise RuntimeError(f"Unable to resolve Orthanc resource {resource_id} to instances: {' | '.join(errors)}")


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
            logger.error("Viewport protection failed for %s: %s", instance_id, roi_err)
        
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

def verify_masked_resource(
    client: OrthancClient,
    new_id: str,
    resource_type: str,
    profile: Dict[str, Any]
) -> Tuple[bool, List[str]]:
    """
    Reruns OCR on the newly masked resource to verify no sensitive text remains in protected zones.
    Uses Series-based sampling to verify only a subset of slices per series.
    """
    try:
        instances = resolve_instances_for_resource(client, new_id)
            
        sensitive_findings = []
        
        ocr_cfg = profile.get("ocr", {})
        langs = ocr_cfg.get("languages", ["en", "tr"])
        gpu = ocr_cfg.get("gpu", False)
        
        zones = profile.get("zones", {})
        top_ratio = zones.get("top_band_ratio", 0.0)
        bottom_ratio = zones.get("bottom_band_ratio", 0.0)
        left_ratio = zones.get("left_band_ratio", 0.0)
        right_ratio = zones.get("right_band_ratio", 0.0)
        
        # Group resolved instances by ParentSeries
        series_groups = {}
        for inst in instances:
            inst_id = inst["ID"] if isinstance(inst, dict) else inst
            
            # Get parent series ID
            series_id = None
            if isinstance(inst, dict):
                series_id = inst.get("ParentSeries")
            
            if not series_id:
                try:
                    inst_details = client.get_instance(inst_id)
                    series_id = inst_details.get("ParentSeries")
                except Exception as ex:
                    logger.warning(f"Could not fetch instance details for {inst_id} during validation: {ex}")
                    series_id = "unknown_series"
                    
            if series_id not in series_groups:
                series_groups[series_id] = []
            series_groups[series_id].append(inst)

        # Sample instances for validation
        sampled_instances = []
        validation_samples = int(ocr_cfg.get("max_validation_samples_per_series", ocr_cfg.get("max_samples_per_series", 2)))
        for series_id, inst_list in series_groups.items():
            N = len(inst_list)
            sampled_indices = select_sample_indices(N, validation_samples)
            for idx in sampled_indices:
                if idx < N:
                    sampled_instances.append(inst_list[idx])
        
        for inst in sampled_instances:
            inst_id = inst["ID"] if isinstance(inst, dict) else inst
            tags = client.get_instance_tags(inst_id)
            img_bytes = client.get_instance_preview(inst_id)
            img = preprocess.bytes_to_numpy_image(img_bytes)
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
                        f"Instance {inst_id}: Found remaining text '{text}' (conf={confidence:.2f}) in protected zones."
                    )
                    
        return len(sensitive_findings) == 0, sensitive_findings
        
    except Exception as e:
        logger.error(f"Post-masking validation error: {e}")
        return False, [f"Validation system error: {str(e)}"]

def apply_pixel_masking_to_resource(
    client: OrthancClient,
    res_id: str,
    resource_type: str,
    res_dets: Dict[str, List[Dict[str, Any]]],
    profile: Dict[str, Any],
    metadata_conf: Dict[str, Any],
    use_anonymize: bool
) -> str:
    """
    Applies de-identification (metadata anonymization) and pixel masking to a study or series.
    Resolves the multi-instance masking bug in Pixels Masker by:
    1. Anonymizing metadata at the study/series level with empty regions.
    2. Resolving new anonymized instances.
    3. Mapping them to original instances via AnonymizedFrom/ModifiedFrom.
    4. Applying pixel-masking on each new instance individually.
    5. Uploading the final masked instances and deleting the intermediate unmasked ones.
    """
    logger.info(f"Applying de-identification to {resource_type} {res_id} (anonymize={use_anonymize})")
    
    # 1. Anonymize metadata with empty regions first
    metadata_only_payload = {
        "Force": True,
        "KeepSource": True,
        "Replace": metadata_conf.get("replace", {}),
        "Remove": metadata_conf.get("remove", []),
        "MaskPixelData": {
            "Regions": []
        }
    }
    
    if resource_type in ("study", "bulk-studies"):
        result = client.modify_study(res_id, metadata_only_payload, anonymize=use_anonymize)
        new_id = resolve_new_id(client, result, "Study", original_id=res_id)
    elif resource_type == "series":
        result = client.modify_series(res_id, metadata_only_payload, anonymize=use_anonymize)
        new_id = resolve_new_id(client, result, "Series", original_id=res_id)
    else:
        raise ValueError(f"Unsupported multi-instance resource type: {resource_type}")
        
    if not new_id:
        raise RuntimeError(f"Failed to resolve new ID for modified {resource_type} {res_id}")
        
    logger.info(f"Metadata-anonymized {resource_type} {res_id} to new ID {new_id}. Applying pixel masking to instances...")
    
    # 2. Query all instances in the newly created anonymized study/series
    new_instances = resolve_instances_for_resource(client, new_id)
    
    # 3. Map new instances to original instances and apply pixel masks
    for new_inst in new_instances:
        new_inst_id = new_inst["ID"] if isinstance(new_inst, dict) else new_inst
        try:
            inst_details = client.get_instance(new_inst_id)
            orig_inst_id = inst_details.get("AnonymizedFrom") or inst_details.get("ModifiedFrom")
            
            if orig_inst_id and orig_inst_id in res_dets and res_dets[orig_inst_id]:
                logger.info(f"Mapping new instance {new_inst_id} to original {orig_inst_id} (found {len(res_dets[orig_inst_id])} regions)")
                
                # Build instance-level masking payload (no metadata changes, keep_source=False)
                inst_dets = {new_inst_id: res_dets[orig_inst_id]}
                inst_payload = build_mask_payload(
                    detections_by_instance=inst_dets,
                    profile_metadata={},
                    default_mask_type=profile.get("mask", {}).get("default_type", "Fill"),
                    default_fill_value=profile.get("mask", {}).get("fill_value", 0),
                    keep_source=False
                )
                
                # Apply pixel mask individually on-the-fly
                dicom_bytes = client.modify_instance(new_inst_id, inst_payload, anonymize=False)
                
                # Upload the final masked instance bytes
                upload_res = client.upload_dicom(dicom_bytes)
                final_inst_id = upload_res.get("ID")
                
                logger.info(f"Uploaded masked instance {final_inst_id} to replace {new_inst_id}")
                
                # Delete the intermediate unmasked anonymized instance from Orthanc
                client._request("DELETE", f"/instances/{new_inst_id}")
                logger.info(f"Deleted intermediate unmasked instance {new_inst_id}")
            else:
                logger.debug(f"New instance {new_inst_id} mapped to original {orig_inst_id} requires no pixel masking.")
        except Exception as e:
            logger.error(f"Error applying pixel masking to new instance {new_inst_id}: {e}")
            raise e
            
    return new_id


@contextmanager
def atomic_export_path(destination: Path):
    """Publish a cached export only after the archive has been closed."""
    with TemporaryDirectory(dir=destination.parent, prefix=".export-") as directory:
        temporary = Path(directory) / destination.name
        yield temporary
        temporary.replace(destination)


def generate_dicom_zip(job_id: str, success_outputs: List[str]):
    """
    Pre-generates the DICOM ZIP archive using Orthanc's tools/create-archive and saves it to disk.
    """
    logger.info(f"Pre-generating DICOM ZIP for job {job_id}...")
    try:
        client = OrthancClient()
        zip_bytes = client.create_archive(success_outputs)
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        dest_path = EXPORTS_DIR / f"{job_id}_dicom.zip"
        with atomic_export_path(dest_path) as temporary, open(temporary, "wb") as f:
            f.write(zip_bytes)
        logger.info(f"Successfully saved DICOM ZIP for job {job_id} to {dest_path}")
    except Exception as e:
        logger.error(f"Failed to pre-generate DICOM ZIP for job {job_id}: {e}")


def clean_filename(name: str) -> str:
    import re
    if not name:
        return "UNKNOWN"
    cleaned = re.sub(r'[\\/*?:"<>|]', '_', str(name))
    return cleaned.strip()


def generate_jpeg_zip(job_id: str, success_outputs: List[str]):
    """
    Pre-generates the JPEG ZIP archive by converting masked instances to JPEGs and saves it to disk.
    """
    logger.info(f"Pre-generating JPEG ZIP for job {job_id}...")
    import zipfile
    import cv2
    import numpy as np
    
    try:
        client = OrthancClient()
        all_instances = []
        
        for res_id in success_outputs:
            try:
                instances = client.get_study_instances(res_id)
                for inst in instances:
                    all_instances.append(inst["ID"])
            except Exception:
                try:
                    instances = client.get_series_instances(res_id)
                    for inst in instances:
                        all_instances.append(inst["ID"])
                except Exception:
                    all_instances.append(res_id)
                    
        if not all_instances:
            logger.warning(f"No DICOM instances resolved from job outputs for JPEG ZIP generation in job {job_id}")
            return
            
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        dest_path = EXPORTS_DIR / f"{job_id}_jpeg.zip"
        with (
            atomic_export_path(dest_path) as temporary,
            zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zip_file,
        ):
            for inst_id in all_instances:
                try:
                    preview_bytes = client.get_instance_preview(inst_id)
                    tags = {}
                    try:
                        tags = client.get_instance_tags(inst_id)
                    except Exception:
                        pass
                        
                    pat_id = clean_filename(tags.get("PatientID", "UNKNOWN_PATIENT"))
                    pat_name = clean_filename(tags.get("PatientName", "UNKNOWN_NAME"))
                    study_date = clean_filename(tags.get("StudyDate", "00000000"))
                    study_desc = clean_filename(tags.get("StudyDescription", "UNKNOWN_STUDY"))
                    series_num = clean_filename(tags.get("SeriesNumber", "0"))
                    modality = clean_filename(tags.get("Modality", "UNKNOWN_MODALITY"))
                    inst_num = clean_filename(tags.get("InstanceNumber", f"inst_{inst_id[:8]}"))
                    
                    img = cv2.imdecode(np.frombuffer(preview_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
                    if img is not None:
                        _, jpeg_bytes = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
                        jpeg_data = jpeg_bytes.tobytes()
                    else:
                        jpeg_data = preview_bytes
                        
                    folder_path = f"{pat_id}_{pat_name}/{study_date}_{study_desc}/{series_num}_{modality}"
                    file_path = f"{folder_path}/{inst_num}.jpg"
                    
                    zip_file.writestr(file_path, jpeg_data)
                except Exception as e:
                    logger.error(f"Failed to convert instance {inst_id} to JPEG during pre-generation: {e}")
                    
        logger.info(f"Successfully saved JPEG ZIP for job {job_id} to {dest_path}")
    except Exception as e:
        logger.error(f"Failed to pre-generate JPEG ZIP for job {job_id}: {e}")


def pre_generate_exports(job_id: str):
    """
    Fetches the successful outputs of a job and triggers DICOM and JPEG ZIP pre-generations.
    """
    logger.info(f"Running pre_generate_exports for job {job_id}")
    outputs = db.get_job_outputs(job_id)
    success_outputs = [
        out["output_resource_id"] if out.get("output_resource_id") else out["source_resource_id"]
        for out in outputs
        if out["status"] in ("success", "validation_warning")
    ]
    if not success_outputs:
        logger.warning(f"No successful outputs found for job {job_id}, skipping export pre-generation.")
        return
        
    generate_dicom_zip(job_id, success_outputs)
    generate_jpeg_zip(job_id, success_outputs)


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
            for suffix in ("_dicom.zip", "_jpeg.zip"):
                file_path = EXPORTS_DIR / f"{job_id}{suffix}"
                if file_path.exists():
                    try:
                        file_path.unlink()
                        logger.info(f"Deleted duplicate job export file: {file_path}")
                    except Exception as e:
                        logger.error(f"Failed to delete duplicate job export file {file_path}: {e}")
                        
            # 2. Delete database records in sqlite
            try:
                db.delete_job_records(job_id)
                logger.info(f"Deleted database records for duplicate job {job_id}")
            except Exception as e:
                logger.error(f"Failed to delete database records for duplicate job {job_id}: {e}")


def get_single_frame_tags(client: OrthancClient, instance_id: str) -> Dict[str, Any]:
    tags = client.get_instance_tags(instance_id)
    try:
        frames = int(tags.get("NumberOfFrames", 1))
    except (TypeError, ValueError):
        raise ValueError("The DICOM frame count is invalid.") from None
    if frames < 1:
        raise ValueError("The DICOM frame count is invalid.")
    if frames > 1:
        raise ValueError(
            "Masking and export require single-frame DICOM. "
            "The selection contains a multi-frame image."
        )
    try:
        has_pixel_matrix = int(tags["Rows"]) > 0 and int(tags["Columns"]) > 0
    except (KeyError, TypeError, ValueError):
        has_pixel_matrix = False
    if not has_pixel_matrix:
        raise ValueError(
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
            except Exception as e:
                logger.error(f"Failed to traverse resource {res_id}: {e}")
                db.insert_output(job_id, res_id, status="failed", error_message=f"Traversal error: {str(e)}")
                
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
                        logger.error("OCR failed for %s, falling back to fixed zones: %s", inst_id, ocr_err)

                if inst_detections is None:
                    inst_detections = get_fixed_zone_regions(width, height, profile)
                    if inst_detections and ocr_cfg.get("roi_protection", True):
                        try:
                            image = preprocess.bytes_to_numpy_image(client.get_instance_preview(inst_id))
                            inst_detections = protect_medical_viewport(inst_detections, image, width, height, ocr_cfg)
                        except Exception as roi_err:
                            logger.error("Viewport protection failed for %s: %s", inst_id, roi_err)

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
                        detected_text=det.get("text"),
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
                
            except Exception as e:
                logger.error(f"Failed to process instance {inst_id} for detections: {e}")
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
                try:
                    res_instances = []
                    if resource_type in ("study", "bulk-studies"):
                        res_instances = [inst["id"] for inst in all_instances if inst["study_id"] == res_id]
                    elif resource_type == "series":
                        res_instances = [inst["id"] for inst in all_instances if inst["series_id"] == res_id]
                    elif resource_type == "instance":
                        res_instances = [res_id]
                        
                    res_dets = {inst: detections_by_instance.get(inst, []) for inst in res_instances if inst in detections_by_instance}
                    
                    if not res_dets:
                        logger.warning(f"No detections to apply for resource {res_id}")
                        db.insert_output(job_id, res_id, status="success", error_message="No masking regions needed.")
                        continue
                        
                    payload = build_mask_payload(
                        detections_by_instance=res_dets,
                        profile_metadata=metadata_conf,
                        default_mask_type=profile.get("mask", {}).get("default_type", "Fill"),
                        default_fill_value=profile.get("mask", {}).get("fill_value", 0),
                        keep_source=True
                    )
                    
                    new_id = None
                    if resource_type in ("study", "bulk-studies"):
                        new_id = apply_pixel_masking_to_resource(
                            client=client,
                            res_id=res_id,
                            resource_type=resource_type,
                            res_dets=res_dets,
                            profile=profile,
                            metadata_conf=metadata_conf,
                            use_anonymize=use_anonymize
                        )
                    elif resource_type == "series":
                        new_id = apply_pixel_masking_to_resource(
                            client=client,
                            res_id=res_id,
                            resource_type=resource_type,
                            res_dets=res_dets,
                            profile=profile,
                            metadata_conf=metadata_conf,
                            use_anonymize=use_anonymize
                        )
                    elif resource_type == "instance":
                        dicom_bytes = client.modify_instance(res_id, payload, anonymize=use_anonymize)
                        upload_res = client.upload_dicom(dicom_bytes)
                        new_id = upload_res.get("ID")
                        
                    # Post-masking validation
                    post_val = profile.get("post_validation", {})
                    if post_val.get("rerun_ocr", False) and new_id:
                        logger.info(f"Running post-masking validation on new resource {new_id}...")
                        is_clean, issues = verify_masked_resource(client, new_id, resource_type, profile)
                        if not is_clean:
                            logger.warning(f"Post-masking validation failed for resource {res_id}: {issues}")
                            fail_on_validation = post_val.get("fail_if_text_remains_in_protected_zones", True)
                            if fail_on_validation:
                                db.insert_output(job_id, res_id, output_resource_id=new_id, status="validation_failed", error_message="; ".join(issues))
                                for issue in issues:
                                    db.log_audit_event(job_id, "validation_failed", "system", new_id, {"detail": issue})
                                review_required_count += 1
                            else:
                                db.insert_output(job_id, res_id, output_resource_id=new_id, status="success", error_message="Validation warning: " + "; ".join(issues))
                                for issue in issues:
                                    db.log_audit_event(job_id, "validation_warning", "system", new_id, {"detail": issue})
                        else:
                            logger.info(f"Post-masking validation passed for resource {new_id}")
                            db.insert_output(job_id, res_id, output_resource_id=new_id, status="success")
                    else:
                        db.insert_output(job_id, res_id, output_resource_id=new_id, status="success")
                        
                except Exception as e:
                    logger.error(f"Failed to apply modification for resource {res_id}: {e}")
                    db.insert_output(job_id, res_id, status="failed", error_message=str(e))
                    failed_instances_count += len(res_instances)
                    db.update_job_progress(
                        job_id,
                        processed_instances=processed_instances_count,
                        masked_regions=masked_regions_count,
                        failed_instances=failed_instances_count,
                        review_required=review_required_count
                    )

        if review_required_count > 0:
            db.complete_job_record(job_id, status="review_required")
        else:
            db.complete_job_record(job_id, status="completed")
            # Pre-generate exports and purge duplicates on success!
            try:
                pre_generate_exports(job_id)
            except Exception as e:
                logger.error(f"Failed to pre-generate exports for completed job {job_id}: {e}")
            try:
                cleanup_duplicate_jobs(job_id)
            except Exception as e:
                logger.error(f"Failed to clean up duplicate jobs for completed job {job_id}: {e}")

        logger.info(f"Finished job processing for job_id: {job_id}")
        
    except Exception as e:
        logger.exception(f"Unexpected error processing job {job_id}: {e}")
        db.complete_job_record(job_id, status="failed", error_message=str(e))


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
            all_instances.extend({"id": inst["ID"], "res_id": res_id} for inst in instances)

        # Previously saved reviews must also pass validation, even if all regions were declined.
        for instance in all_instances:
            get_single_frame_tags(client, instance["id"])

        profile = load_profile(job["profile"])
        detections = db.get_job_detections(job_id)
        approved_dets = [d for d in detections if d["approved"] == 1]
        
        if not approved_dets:
            logger.info("No approved detections to apply.")
            db.complete_job_record(job_id, status="completed", error_message="No approved regions.")
            return
            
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

        review_required_count = 0
        for res_id in resource_ids:
            try:
                res_instances = [inst["id"] for inst in all_instances if inst["res_id"] == res_id]
                res_dets = {inst: detections_by_instance.get(inst, []) for inst in res_instances if inst in detections_by_instance}
                res_detection_ids = [
                    det_id
                    for inst in res_instances
                    for det_id in detection_ids_by_instance.get(inst, [])
                ]
                
                if not res_dets:
                    db.insert_output(job_id, res_id, status="success", error_message="No approved regions to mask.")
                    continue
                    
                payload = build_mask_payload(
                    detections_by_instance=res_dets,
                    profile_metadata=metadata_conf,
                    default_mask_type=profile.get("mask", {}).get("default_type", "Fill"),
                    default_fill_value=profile.get("mask", {}).get("fill_value", 0),
                    keep_source=True
                )
                
                new_id = None
                if resource_type in ("study", "bulk-studies"):
                    new_id = apply_pixel_masking_to_resource(
                        client=client,
                        res_id=res_id,
                        resource_type=resource_type,
                        res_dets=res_dets,
                        profile=profile,
                        metadata_conf=metadata_conf,
                        use_anonymize=use_anonymize
                    )
                elif resource_type == "series":
                    new_id = apply_pixel_masking_to_resource(
                        client=client,
                        res_id=res_id,
                        resource_type=resource_type,
                        res_dets=res_dets,
                        profile=profile,
                        metadata_conf=metadata_conf,
                        use_anonymize=use_anonymize
                    )
                elif resource_type == "instance":
                    dicom_bytes = client.modify_instance(res_id, payload, anonymize=use_anonymize)
                    upload_res = client.upload_dicom(dicom_bytes)
                    new_id = upload_res.get("ID")
                    
                # Post-masking validation on manually approved output
                post_val = profile.get("post_validation", {})
                if post_val.get("rerun_ocr", False) and new_id:
                    logger.info(f"Running post-masking validation on new resource {new_id}...")
                    is_clean, issues = verify_masked_resource(client, new_id, resource_type, profile)
                    if not is_clean:
                        logger.warning(f"Post-masking validation failed for resource {res_id}: {issues}")
                        db.insert_output(job_id, res_id, output_resource_id=new_id, status="validation_warning", error_message="Validation warning: " + "; ".join(issues))
                        for issue in issues:
                            db.log_audit_event(job_id, "validation_failed", "operator", new_id, {"detail": issue})
                    else:
                        logger.info(f"Post-masking validation passed for resource {new_id}")
                        db.insert_output(job_id, res_id, output_resource_id=new_id, status="success")
                else:
                    db.insert_output(job_id, res_id, output_resource_id=new_id, status="success")
                db.mark_detections_applied(job_id, res_detection_ids)
                    
            except Exception as e:
                logger.error(f"Failed to apply approved modification for resource {res_id}: {e}")
                db.insert_output(job_id, res_id, status="failed", error_message=str(e))

        if review_required_count > 0:
            db.complete_job_record(job_id, status="review_required")
        else:
            db.complete_job_record(job_id, status="completed")
            # Pre-generate exports and purge duplicates on success!
            try:
                pre_generate_exports(job_id)
            except Exception as e:
                logger.error(f"Failed to pre-generate exports for approved job {job_id}: {e}")
            try:
                cleanup_duplicate_jobs(job_id)
            except Exception as e:
                logger.error(f"Failed to clean up duplicate jobs for approved job {job_id}: {e}")
            
    except Exception as e:
        logger.exception(f"Error applying approved detections for job {job_id}: {e}")
        db.complete_job_record(job_id, status="failed", error_message=str(e))
