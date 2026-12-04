import numpy as np
import pytest
from backend.app.ocr import preprocess
from backend.app.jobs import get_box_overlap_ratio

def test_detect_medical_roi_with_ultrasound_cone():
    # Create a simulated 512x512 image (pure black background)
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    
    # Draw a simulated large white triangle in the center representing the medical viewport (cone)
    # Viewport boundaries: top at (256, 100), bottom-left at (100, 450), bottom-right at (412, 450)
    pts = np.array([[256, 100], [100, 450], [412, 450]], dtype=np.int32)
    import cv2
    cv2.fillPoly(img, [pts], (255, 255, 255))
    
    # Run ROI detection
    roi = preprocess.detect_medical_roi(img)
    
    # Assert ROI bounds are found and correct
    assert roi is not None
    x1, y1, x2, y2 = roi
    
    # The bounding box of the triangle should enclose the triangle:
    # x ranges from ~100 to ~412, y ranges from ~100 to ~450
    assert x1 <= 120
    assert y1 <= 120
    assert x2 >= 390
    assert y2 >= 440

def test_detect_medical_roi_empty():
    # If the image is pure black, no medical ROI should be detected
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    roi = preprocess.detect_medical_roi(img)
    assert roi is None

def test_detect_medical_roi_too_small():
    # If the white area is extremely small (< 5% area), it should be discarded
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    import cv2
    cv2.rectangle(img, (20, 20), (30, 30), (255, 255, 255), -1) # 10x10 square is 100 pixels, which is < 5% of 512x512 (262144)
    
    roi = preprocess.detect_medical_roi(img)
    assert roi is None

def test_get_box_overlap_ratio():
    # 1. Total overlap
    box_a = (10, 10, 50, 50)
    box_b = (10, 10, 50, 50)
    ratio = get_box_overlap_ratio(box_a, box_b)
    assert ratio == 1.0
    
    # 2. No overlap
    box_a = (10, 10, 20, 20)
    box_b = (30, 30, 40, 40)
    ratio = get_box_overlap_ratio(box_a, box_b)
    assert ratio == 0.0
    
    # 3. Partial overlap (50%)
    box_a = (10, 10, 30, 30) # Area = 400
    box_b = (20, 10, 40, 30) # Overlap area is (20 to 30) x (10 to 30) = 10 x 20 = 200
    ratio = get_box_overlap_ratio(box_a, box_b)
    assert ratio == 0.5

def test_detect_medical_roi_mask_ultrasound_cone():
    # Create a simulated 512x512 image (pure black background)
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    
    # Draw a simulated large white triangle in the center representing the medical viewport (cone)
    pts = np.array([[256, 100], [100, 450], [412, 450]], dtype=np.int32)
    import cv2
    cv2.fillPoly(img, [pts], (255, 255, 255))
    
    # Run ROI mask detection
    mask = preprocess.detect_medical_roi_mask(img)
    
    # Assert mask is returned and has correct properties
    assert mask is not None
    assert mask.shape == (512, 512)
    
    # The center of the triangle (256, 300) should be 255 in the mask
    assert mask[300, 256] == 255
    
    # The corners (10, 10) should be 0 in the mask
    assert mask[10, 10] == 0

def test_detect_medical_roi_mask_empty():
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    mask = preprocess.detect_medical_roi_mask(img)
    assert mask is None

def test_detect_medical_roi_mask_too_small():
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    import cv2
    cv2.rectangle(img, (20, 20), (30, 30), (255, 255, 255), -1)
    mask = preprocess.detect_medical_roi_mask(img)
    assert mask is None

def test_detect_medical_roi_mask_dual_viewports():
    # Create a simulated 512x512 image (pure black background)
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    
    # Draw two separate large white triangles representing dual viewports (e.g. grayscale and contrast scans side by side)
    # Viewport 1 (left): Points at [128, 100], [40, 450], [216, 450]
    # Viewport 2 (right): Points at [384, 100], [296, 450], [472, 450]
    pts1 = np.array([[128, 100], [40, 450], [216, 450]], dtype=np.int32)
    pts2 = np.array([[384, 100], [296, 450], [472, 450]], dtype=np.int32)
    import cv2
    cv2.fillPoly(img, [pts1], (255, 255, 255))
    cv2.fillPoly(img, [pts2], (255, 255, 255))
    
    # Detect ROI bounding box
    roi = preprocess.detect_medical_roi(img)
    assert roi is not None
    x1, y1, x2, y2 = roi
    # The bounding box should enclose BOTH viewports:
    # x ranges from ~40 to ~472, y ranges from ~100 to ~450
    assert x1 <= 50
    assert y1 <= 130
    assert x2 >= 460
    assert y2 >= 440
    
    # Detect mask
    mask = preprocess.detect_medical_roi_mask(img)
    assert mask is not None
    assert mask.shape == (512, 512)
    
    # Both viewport centers should be protected (255)
    assert mask[300, 128] == 255
    assert mask[300, 384] == 255
    
    # Background in the middle (e.g. x=256) should be background (0)
    assert mask[300, 256] == 0

def test_detect_medical_roi_mask_dilation():
    # Verify that the mask boundary has been dilated/expanded outwards.
    img = np.zeros((512, 512, 3), dtype=np.uint8)
    
    # Draw a single white rectangle as medical viewport
    import cv2
    cv2.rectangle(img, (100, 100), (300, 300), (255, 255, 255), -1)
    
    # Get mask (which has 5x5 dilation)
    mask = preprocess.detect_medical_roi_mask(img)
    assert mask is not None
    
    # The original rectangle boundary was from x=100 to x=300, y=100 to y=300.
    # With a 5x5 dilation, the mask should extend outwards by 2 pixels in all directions.
    # Therefore, points at x=98 and x=302 should be 255!
    assert mask[200, 98] == 255
    assert mask[200, 302] == 255
    # Points at x=97 and x=303 should be 0
    assert mask[200, 97] == 0
    assert mask[200, 303] == 0
