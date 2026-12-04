import unittest
from unittest.mock import MagicMock, patch
import numpy as np
import cv2

from backend.app.ocr import preprocess

class TestViewportSegmentation(unittest.TestCase):
    def setUp(self):
        # Reset cached sessions
        preprocess._seg_session = None

    def test_letterbox_padding(self):
        """
        Verify that the letterbox scaling and padding math is correct.
        """
        # Create a mock YOLOv8SegONNX instance (without loading actual weights)
        with patch("onnxruntime.InferenceSession") as mock_sess:
            seg = preprocess.YOLOv8SegONNX("mock_model.onnx")
            
            # Simulate a 1920x1080 landscape image
            img = np.zeros((1080, 1920, 3), dtype=np.uint8)
            new_img, ratio, (dw, dh) = seg.letterbox(img, new_shape=(640, 640))
            
            # Expected shape: 640x640
            self.assertEqual(new_img.shape[:2], (640, 640))
            # Ratio should be 640 / 1920
            self.assertAlmostEqual(ratio, 640 / 1920, places=4)
            # dh should be (640 - (1080 * ratio)) / 2
            expected_h = int(round(1080 * ratio))
            self.assertAlmostEqual(dh, (640 - expected_h) / 2)
            # dw should be 0 since width is scaled to fit exactly
            self.assertEqual(dw, 0)

    @patch("backend.app.config.VIEWPORT_SEGMENTATION_ENGINE", "yolov8_seg")
    @patch("backend.app.config.SEGMENTATION_MODEL_PATH")
    def test_yolov8_seg_fallback_when_model_missing(self, mock_path):
        """
        Verify that detect_medical_roi_mask automatically falls back to classic
        contour-based segmentation if the ONNX model file does not exist.
        """
        # Mock the path as non-existent
        mock_path.is_file.return_value = False
        
        # Verify get_seg_session returns None
        self.assertIsNone(preprocess.get_seg_session())
        
        # Test detect_medical_roi_mask classic fallback with a mock image
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        # Draw a white rectangle representing viewport
        img[20:80, 20:80] = 255
        
        mask = preprocess.detect_medical_roi_mask(img)
        self.assertIsNotNone(mask)
        # Should be a binary mask (0 and 255)
        self.assertTrue(np.any(mask == 255))

    @patch("backend.app.config.VIEWPORT_SEGMENTATION_ENGINE", "yolov8_seg")
    def test_predict_mask_reconstruction(self):
        """
        Verify the matrix multiplication mask reconstruction math in predict().
        """
        with patch("onnxruntime.InferenceSession") as mock_sess:
            # Mock the ONNX session run output
            # Output 0: detection info [1, 116, 8400]
            # Output 1: prototype masks [1, 32, 160, 160]
            mock_session_instance = mock_sess.return_value
            
            # Setup a mock prediction: 1 valid detection of a viewport
            # box center (320, 320), w=200, h=200, score=0.9
            mock_out0 = np.zeros((1, 116, 8400), dtype=np.float32)
            mock_out0[0, 0, 0] = 320.0  # x_center
            mock_out0[0, 1, 0] = 320.0  # y_center
            mock_out0[0, 2, 0] = 200.0  # w
            mock_out0[0, 3, 0] = 200.0  # h
            mock_out0[0, 4, 0] = 0.9    # conf score
            # Fill first mask coefficient (starts at 4 + num_classes = 4 + 80 = 84)
            mock_out0[0, 84, 0] = 10.0   # strong positive coefficient for prototype 0
            
            # Prototype masks
            mock_out1 = np.zeros((1, 32, 160, 160), dtype=np.float32)
            # Make prototype 0 have a circle of positive values in center
            mock_out1[0, 0, 40:120, 40:120] = 5.0
            
            mock_session_instance.run.return_value = [mock_out0, mock_out1]
            mock_session_instance.get_inputs.return_value = [MagicMock(name="images")]
            
            seg = preprocess.YOLOv8SegONNX("mock_model.onnx")
            
            # Create a test input image
            img = np.zeros((640, 640, 3), dtype=np.uint8)
            mask = seg.predict(img)
            
            self.assertIsNotNone(mask)
            self.assertEqual(mask.shape, (640, 640))
            # The mask should have non-zero pixels around the center
            self.assertTrue(np.any(mask == 255))
            self.assertEqual(mask[0, 0], 0)
            self.assertEqual(mask[320, 320], 255)
