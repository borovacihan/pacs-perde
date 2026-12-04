from pathlib import Path
from backend.app.config_loader import load_config, get_app_dir

# Load dynamic resolved configuration overrides (config.json -> Env -> Defaults)
_cfg = load_config()

PROJECT_ROOT = get_app_dir()
PROFILES_DIR = Path(_cfg["PROFILES_DIR"])
DATABASE_PATH = Path(_cfg["DATABASE_PATH"])
EXPORTS_DIR = Path(_cfg["EXPORTS_DIR"])
MODELS_DIR = Path(_cfg["MODELS_DIR"])

# Orthanc Settings
ORTHANC_URL = _cfg["ORTHANC_URL"]
ORTHANC_USER = _cfg["ORTHANC_USER"]
ORTHANC_PASSWORD = _cfg["ORTHANC_PASSWORD"]

# App Settings
LOG_LEVEL = _cfg["LOG_LEVEL"]
DEFAULT_PROFILE = _cfg["DEFAULT_PROFILE"]
PORT = _cfg["PORT"]
BIND_HOST = _cfg["BIND_HOST"]

# Deep Learning Engine Settings
OCR_ENGINE = _cfg["OCR_ENGINE"]
COMPUTE_MODE = _cfg["COMPUTE_MODE"]
ALLOW_MODEL_DOWNLOAD = _cfg["ALLOW_MODEL_DOWNLOAD"]
VIEWPORT_SEGMENTATION_ENGINE = _cfg["VIEWPORT_SEGMENTATION_ENGINE"]
SEGMENTATION_MODEL_PATH = PROJECT_ROOT / _cfg["SEGMENTATION_MODEL_PATH"]
