from typing import List, Dict, Any

def check_overlap(boxA: Dict[str, int], boxB: Dict[str, int], dist: int) -> bool:
    x1_A, y1_A, x2_A, y2_A = boxA["origin_x"], boxA["origin_y"], boxA["end_x"], boxA["end_y"]
    x1_B, y1_B, x2_B, y2_B = boxB["origin_x"], boxB["origin_y"], boxB["end_x"], boxB["end_y"]
    
    # Expand box A by dist
    x1_A_exp = x1_A - dist
    x2_A_exp = x2_A + dist
    y1_A_exp = y1_A - dist
    y2_A_exp = y2_A + dist
    
    overlap_x = min(x2_A_exp, x2_B) >= max(x1_A_exp, x1_B)
    overlap_y = min(y2_A_exp, y2_B) >= max(y1_A_exp, y1_B)
    
    return overlap_x and overlap_y

def merge_two(boxA: Dict[str, int], boxB: Dict[str, int]) -> Dict[str, int]:
    return {
        "origin_x": min(boxA["origin_x"], boxB["origin_x"]),
        "origin_y": min(boxA["origin_y"], boxB["origin_y"]),
        "end_x": max(boxA["end_x"], boxB["end_x"]),
        "end_y": max(boxA["end_y"], boxB["end_y"])
    }

def merge_boxes(boxes: List[Dict[str, int]], dist: int, width: int, height: int) -> List[Dict[str, int]]:
    if not boxes:
        return []
        
    def clamp(box):
        return {
            "origin_x": max(0, min(box["origin_x"], width)),
            "origin_y": max(0, min(box["origin_y"], height)),
            "end_x": max(0, min(box["end_x"], width)),
            "end_y": max(0, min(box["end_y"], height))
        }
        
    clamped_boxes = [clamp(b) for b in boxes]
    
    merged = True
    while merged:
        merged = False
        new_boxes = []
        used = set()
        for i in range(len(clamped_boxes)):
            if i in used:
                continue
            current = clamped_boxes[i]
            for j in range(i + 1, len(clamped_boxes)):
                if j in used:
                    continue
                if check_overlap(current, clamped_boxes[j], dist):
                    current = merge_two(current, clamped_boxes[j])
                    used.add(j)
                    merged = True
            new_boxes.append(current)
            used.add(i)
        clamped_boxes = new_boxes
    return clamped_boxes

def build_mask_payload(
    detections_by_instance: Dict[str, List[Dict[str, Any]]],
    profile_metadata: Dict[str, Any],
    default_mask_type: str = "Fill",
    default_fill_value: int = 0,
    keep_source: bool = True
) -> Dict[str, Any]:
    """
    Builds the Orthanc Pixels Masker API payload.
    - detections_by_instance: Dict mapping instance_id -> list of raw detections.
      Each detection: {"origin_x", "origin_y", "end_x", "end_y", "image_width", "image_height", "mask_type", "fill_value"}
    """
    regions = []
    
    for instance_id, detections in detections_by_instance.items():
        if not detections:
            continue
            
        # Get dimensions from the first detection or default
        width = detections[0].get("image_width", 2048)
        height = detections[0].get("image_height", 2048)
        
        # Merge bounding boxes
        merged_detections = merge_boxes(detections, dist=6, width=width, height=height)
        
        for det in merged_detections:
            mask_type = det.get("mask_type", default_mask_type)
            fill_value = det.get("fill_value", default_fill_value)
            
            regions.append({
                "MaskType": mask_type,
                "FillValue": fill_value,
                "RegionType": "2D",
                "Origin": [det["origin_x"], det["origin_y"]],
                "End": [det["end_x"], det["end_y"]],
                "TargetInstances": [instance_id]
            })

    payload = {
        "Force": True,
        "KeepSource": keep_source,
        "Replace": profile_metadata.get("replace", {}),
        "Remove": profile_metadata.get("remove", []),
        "MaskPixelData": {
            "Regions": regions
        }
    }
    
    return payload
