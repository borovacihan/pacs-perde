import sys
import unittest
from unittest.mock import MagicMock, patch
import numpy as np

from backend.app.ocr import reader
from backend.app import config

class TestPaddleOCREngine(unittest.TestCase):
    def setUp(self):
        # Clear cached readers to force initialization logic
        reader._readers.clear()

    @patch("backend.app.ocr.reader.OCR_ENGINE", "paddleocr")
    def test_get_reader_paddleocr_success(self):
        """
        Verify that get_reader initializes and caches RapidOCR when OCR_ENGINE is paddleocr.
        """
        mock_rapid = MagicMock()
        with patch.dict(sys.modules, {"rapidocr_onnxruntime": MagicMock(RapidOCR=mock_rapid)}):
            res = reader.get_reader(["en"])
            # Should call RapidOCR constructor once
            mock_rapid.assert_called_once()
            # Result should be cached
            self.assertEqual(reader._readers[",".join(["en"]) + "_gpu=False_engine=paddleocr"], res)

    @patch("backend.app.ocr.reader.OCR_ENGINE", "paddleocr")
    @patch("backend.app.ocr.reader.get_easyocr_reader")
    def test_get_reader_paddleocr_fallback(self, mock_get_easyocr):
        """
        Verify that if RapidOCR fails to load, get_reader gracefully falls back to EasyOCR.
        """
        # Simulate import error or initialization crash
        with patch.dict(sys.modules, {"rapidocr_onnxruntime": None}):
            mock_easy_reader = MagicMock()
            mock_get_easyocr.return_value = mock_easy_reader
            
            res = reader.get_reader(["en"])
            
            mock_get_easyocr.assert_called_once()
            self.assertEqual(res, mock_easy_reader)

    def test_detect_text_paddleocr_formatting(self):
        """
        Verify that detect_text standardizes RapidOCR output lists correctly.
        """
        # Create a mock RapidOCR instance of class RapidOCR
        class RapidOCR:
            def __init__(self, return_val):
                self.return_val = return_val
            def __call__(self, img):
                return self.return_val
                
        # Mock rapidocr output: (results, elapse)
        # results: list of [box, text, score]
        mock_box = [[10, 10], [50, 10], [50, 30], [10, 30]]
        mock_results = [
            [mock_box, " PATIENT NAME ", 0.95],
            [mock_box, "123456", 0.88]
        ]
        mock_rapid_instance = RapidOCR((mock_results, [0.1, 0.1, 0.1]))
        
        img = np.zeros((100, 100, 3), dtype=np.uint8)
        detections = reader.detect_text(img, mock_rapid_instance)
        
        # Check detections count and standardized shape
        self.assertEqual(len(detections), 2)
        self.assertEqual(detections[0]["text"], "PATIENT NAME")
        self.assertEqual(detections[0]["confidence"], 0.95)
        self.assertEqual(detections[0]["bbox"], mock_box)
        
        self.assertEqual(detections[1]["text"], "123456")
        self.assertEqual(detections[1]["confidence"], 0.88)
