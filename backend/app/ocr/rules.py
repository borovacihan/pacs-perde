import re
import difflib
import logging
from typing import Dict, Any, List, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_SENSITIVE_PATTERNS = [
    (r"\b[0-9]{6,12}\b", "numeric-id-like"),
    (r"\b(19|20)[0-9]{2}[-./]?[0-9]{2}[-./]?[0-9]{2}\b", "date-like-1"),
    (r"\b[0-9]{2}[-./][0-9]{2}[-./](19|20)[0-9]{2}\b", "date-like-2"),
    (r"\b[1-9][0-9]{10}\b", "turkish-tc-like")
]

DEFAULT_SENSITIVE_WORDS = {
    "hasta", "patient", "name", "id", "dob", "birth", 
    "accession", "protocol", "dr", "hekim", "operator", "kurum", "hospital",
    "clinical", "clin", "device", "serial", "mfg",
    "geburtsdatum", "krankenhaus", "geratenummer", "seriennummer"
}

DEFAULT_DEVICE_WORDS = {
    "logiq", "logiq e9", "ge", "voluson", "vivid", "philips",
    "siemens", "canon", "toshiba"
}

MEASUREMENT_LABEL = re.compile(
    r"(?:d(?:[1-4])?\s*[:=]\s*)?[+-]?\d{1,4}(?:[.,]\d+)?\s*(?:mm|cm)(?:/s)?",
    re.IGNORECASE,
)


def is_measurement_label(text: str) -> bool:
    return bool(MEASUREMENT_LABEL.fullmatch(text.strip()))


def normalize_text(text: str) -> str:
    """
    Normalizes string by lowering case and replacing Turkish characters for robust match.
    """
    if not text:
        return ""
    text = text.lower()
    mapping = {
        'ı': 'i', 'ş': 's', 'ğ': 'g', 'ç': 'c', 'ö': 'o', 'ü': 'u',
        'i̇': 'i'  # handle dotted i issues
    }
    for k, v in mapping.items():
        text = text.replace(k, v)
    return text.strip()

def fuzzy_match(ocr_text: str, tag_val: str, threshold: float = 0.70) -> bool:
    """
    Compares two strings using difflib.SequenceMatcher.
    """
    if not ocr_text or not tag_val:
        return False
        
    norm_ocr = normalize_text(ocr_text)
    norm_tag = normalize_text(tag_val)
    
    # 1. Exact match on normalized strings
    if norm_ocr == norm_tag or norm_tag in norm_ocr or norm_ocr in norm_tag:
        return True
        
    # 2. Fuzzy match ratio
    ratio = difflib.SequenceMatcher(None, norm_ocr, norm_tag).ratio()
    return ratio >= threshold

def is_device_text(text: str, profile: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """
    Detects scanner/device labels even when OCR returns a partial token such as
    "LogIQ" instead of "LogIQ E9". This is intentionally permissive because the
    downstream action is masking peripheral burned-in labels.
    """
    normalized = normalize_text(text)
    if not normalized:
        return False, None

    configured_words = profile.get("ocr", {}).get("device_words", [])
    words = set(DEFAULT_DEVICE_WORDS)
    words.update(normalize_text(str(w)) for w in configured_words if str(w).strip())

    compact = re.sub(r"[^a-z0-9]+", "", normalized)
    for word in words:
        norm_word = normalize_text(word)
        compact_word = re.sub(r"[^a-z0-9]+", "", norm_word)
        if len(compact_word) < 2:
            continue
            
        # If the word is very short (2 characters like "ge"), require a whole-word match
        if len(norm_word) <= 2:
            pattern = r"\b" + re.escape(norm_word) + r"\b"
            if re.search(pattern, normalized):
                return True, f"device-word:{word}"
            continue
            
        if norm_word in normalized or compact_word in compact:
            return True, f"device-word:{word}"
        if len(compact_word) >= 4 and difflib.SequenceMatcher(None, compact, compact_word).ratio() >= 0.72:
            return True, f"device-fuzzy:{word}"

    return False, None

def should_mask_text(
    text: str,
    confidence: float,
    dicom_tags: Dict[str, Any],
    profile: Dict[str, Any]
) -> Tuple[bool, Optional[str]]:
    """
    Decides whether a text detection contains sensitive information.
    Returns (should_mask, reason).
    """
    ocr_conf = profile.get("ocr", {})
    min_confidence = ocr_conf.get("confidence_threshold", 0.45)
    
    if confidence < min_confidence:
        logger.debug("Skipping OCR detection due to low confidence: %.3f < %.3f", confidence, min_confidence)
        return False, None
        
    normalized_ocr = normalize_text(text)
    if not normalized_ocr:
        return False, None

    is_device, device_reason = is_device_text(text, profile)
    if is_device:
        return True, device_reason
        
    # 1. Check known sensitive words list (exact word match or substring)
    # Check if any sensitive word is in the normalized OCR text
    for word in DEFAULT_SENSITIVE_WORDS:
        if len(word) >= 3 and word in normalized_ocr:
            return True, f"word-match:{word}"
            
    # 2. Check regex patterns
    for pattern, name in DEFAULT_SENSITIVE_PATTERNS:
        if re.search(pattern, text):
            return True, f"regex-match:{name}"
            
    # 3. Check fuzzy match against DICOM tags
    # Sensitive tags to match against: PatientName, PatientID, AccessionNumber, InstitutionName, ReferringPhysicianName, DeviceSerialNumber etc.
    tags_to_check = [
        "PatientName", "PatientID", "AccessionNumber", "InstitutionName", 
        "ReferringPhysicianName", "PerformingPhysicianName", "OperatorsName", 
        "DeviceSerialNumber", "PatientBirthDate"
    ]
    
    for tag_name in tags_to_check:
        tag_val = dicom_tags.get(tag_name)
        if tag_val:
            tag_val_str = str(tag_val).strip()
            # If tag is PatientName, we can also check individual parts (e.g. FirstName, LastName)
            if fuzzy_match(text, tag_val_str):
                return True, f"fuzzy-match:{tag_name}"
                
            # If PatientName contains multiple parts, check space-separated parts
            if tag_name == "PatientName" and " " in tag_val_str:
                parts = tag_val_str.split(" ")
                for part in parts:
                    if len(part) >= 3 and fuzzy_match(text, part, threshold=0.80):
                        return True, f"fuzzy-match-part:{tag_name}"
                        
    return False, None
