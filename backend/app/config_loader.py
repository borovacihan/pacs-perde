import os
import sys
import json
import logging
from pathlib import Path
from typing import Dict, Any

logger = logging.getLogger(__name__)

def get_app_dir() -> Path:
    """
    Returns the application root directory.
    When running as a compiled PyInstaller executable, it returns the folder containing the EXE.
    Otherwise, returns the workspace project root.
    """
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent.resolve()
    else:
        return Path(__file__).resolve().parent.parent.parent

def get_profiles_dir() -> Path:
    """
    Returns the profiles directory.
    Checks in the executable folder first, then bundled _MEIPASS, then dev root.
    """
    app_dir = get_app_dir()
    app_profiles = app_dir / "profiles"
    if app_profiles.exists() and app_profiles.is_dir():
        return app_profiles

    if hasattr(sys, '_MEIPASS'):
        meipass_profiles = Path(sys._MEIPASS) / "profiles"
        if meipass_profiles.exists():
            return meipass_profiles

    return Path(__file__).resolve().parent.parent.parent / "profiles"


def get_data_dir() -> Path:
    configured = os.getenv("PACS_DATA_DIR")
    return Path(configured).expanduser().resolve() if configured else get_app_dir()


def get_models_dir() -> Path:
    """
    Returns the models directory where EasyOCR weights are stored.
    Checks in the executable folder first (app_dir / "models"),
    then bundled _MEIPASS, then dev fallback to C:/Users/.../.EasyOCR/model.
    """
    configured = os.getenv("PACS_MODELS_DIR")
    if configured:
        return Path(configured).expanduser().resolve()

    app_dir = get_app_dir()
    data_models = get_data_dir() / "models"
    for model_dir in (data_models, app_dir / "models"):
        if model_dir.is_dir():
            return model_dir

    if hasattr(sys, '_MEIPASS'):
        meipass_models = Path(sys._MEIPASS) / "models"
        if meipass_models.exists():
            return meipass_models

    # Dev fallback: use user home folder
    home_models = Path.home() / ".EasyOCR" / "model"
    if home_models.exists():
        return home_models

    return data_models

def load_config() -> Dict[str, Any]:
    """
    Loads configuration settings from config.json at the app directory,
    falling back to environment variables or standard defaults.
    """
    data_dir = get_data_dir()
    config_path = data_dir / "config.json"
    
    config_data = {}
    if config_path.exists():
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                config_data = json.load(f)
                logger.info(f"Loaded configuration overrides from local config: {config_path}")
        except Exception as e:
            logger.error(f"Error loading config.json from {config_path}: {e}")
            
    compute_mode = str(os.getenv("PACS_COMPUTE_MODE", config_data.get("COMPUTE_MODE", "auto"))).strip().lower()
    if compute_mode not in {"auto", "cpu"}:
        logger.warning("Unknown compute mode %r. Using CPU mode.", compute_mode)
        compute_mode = "cpu"

    allow_download = os.getenv("PACS_ALLOW_MODEL_DOWNLOAD", config_data.get("ALLOW_MODEL_DOWNLOAD", False))
    # The compute override applies even when a packaged config has an automatic default.
    resolved = {
        "PORT": int(config_data.get("PORT", os.getenv("PACS_PERDE_PORT", 8000))),
        "BIND_HOST": os.getenv("PACS_BIND_HOST", config_data.get("BIND_HOST", "127.0.0.1")),
        "ORTHANC_URL": config_data.get("ORTHANC_URL", os.getenv("ORTHANC_URL", "http://localhost:8042")),
        "ORTHANC_USER": config_data.get("ORTHANC_USER", os.getenv("ORTHANC_USER", "")),
        "ORTHANC_PASSWORD": config_data.get("ORTHANC_PASSWORD", os.getenv("ORTHANC_PASSWORD", "")),
        "LOG_LEVEL": config_data.get("LOG_LEVEL", os.getenv("LOG_LEVEL", "INFO")),
        "DEFAULT_PROFILE": config_data.get("DEFAULT_PROFILE", "research-deid-v1"),
        "DATABASE_PATH": config_data.get("DATABASE_PATH", str(data_dir / "pacs_perde.db")),
        "EXPORTS_DIR": config_data.get("EXPORTS_DIR", str(data_dir / "exports")),
        "PROFILES_DIR": get_profiles_dir(),
        "MODELS_DIR": str(get_models_dir()),
        "OCR_ENGINE": config_data.get("OCR_ENGINE", os.getenv("OCR_ENGINE", "easyocr")),
        "COMPUTE_MODE": compute_mode,
        "ALLOW_MODEL_DOWNLOAD": str(allow_download).strip().lower() in {"true", "1", "yes"},
        "VIEWPORT_SEGMENTATION_ENGINE": config_data.get("VIEWPORT_SEGMENTATION_ENGINE", os.getenv("VIEWPORT_SEGMENTATION_ENGINE", "classic")),
        "SEGMENTATION_MODEL_PATH": config_data.get("SEGMENTATION_MODEL_PATH", os.getenv("SEGMENTATION_MODEL_PATH", "models/viewport_yolov8n_seg.onnx"))
    }
    
    return resolved
