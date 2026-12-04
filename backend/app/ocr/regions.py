from typing import List, Dict, Any
from backend.app.masker.payload_builder import merge_boxes

def bbox_to_region(
    bbox: List[List[int]],
    scale_x: float,
    scale_y: float,
    margin_px: int,
    dicom_width: int,
    dicom_height: int
) -> Dict[str, int]:
    """
    Converts OCR bbox [[x1,y1], [x2,y2], [x3,y3], [x4,y4]] to axis-aligned coordinates,
    scales them to the DICOM dimensions, adds margins, and clamps them.
    """
    xs = [pt[0] for pt in bbox]
    ys = [pt[1] for pt in bbox]
    
    min_x = min(xs)
    min_y = min(ys)
    max_x = max(xs)
    max_y = max(ys)
    
    # Scale coordinates
    origin_x = int(min_x * scale_x)
    origin_y = int(min_y * scale_y)
    end_x = int(max_x * scale_x)
    end_y = int(max_y * scale_y)
    
    # Apply margin
    origin_x = origin_x - margin_px
    origin_y = origin_y - margin_px
    end_x = end_x + margin_px
    end_y = end_y + margin_px
    
    # Clamp inside original DICOM boundary
    origin_x = max(0, min(origin_x, dicom_width))
    origin_y = max(0, min(origin_y, dicom_height))
    end_x = max(0, min(end_x, dicom_width))
    end_y = max(0, min(end_y, dicom_height))
    
    return {
        "origin_x": origin_x,
        "origin_y": origin_y,
        "end_x": end_x,
        "end_y": end_y
    }

def merge_and_clamp_regions(
    regions: List[Dict[str, int]],
    merge_dist: int,
    dicom_width: int,
    dicom_height: int
) -> List[Dict[str, int]]:
    """
    Merges overlapping or close rectangles and clamps coordinates.
    Reuses the merge_boxes logic from payload_builder.
    """
    return merge_boxes(regions, dist=merge_dist, width=dicom_width, height=dicom_height)
