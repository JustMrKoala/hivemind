import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
UPLOAD_DIR = BASE_DIR / "uploads"
STATIC_DIR = BASE_DIR / "static"
DIST_DIR = ROOT_DIR / "dist"
DATA_DIR = BASE_DIR / "data"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
DIST_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Display name shown in the admin panel and browser tab. Set REMOSPEAKER_APP_NAME to
# rebrand the UI without touching code. (Internal names, e.g. the client EXE and install
# folder, stay "RemoSpeaker"; see the README's Branding section for a full rebrand.)
APP_NAME = os.environ.get("REMOSPEAKER_APP_NAME", "RemoSpeaker").strip() or "RemoSpeaker"

HOST = os.environ.get("REMOSPEAKER_HOST", "0.0.0.0")
PORT = int(os.environ.get("REMOSPEAKER_PORT", "18765"))
DEFAULT_ADMIN_PASSWORD = "default"
DEFAULT_CLIENT_TOKEN = "remo-client-secret"
CLIENT_TOKEN = os.environ.get("REMOSPEAKER_CLIENT_TOKEN", DEFAULT_CLIENT_TOKEN)
PUBLIC_BASE_URL = os.environ.get("REMOSPEAKER_PUBLIC_URL", "").rstrip("/")
MAX_UPLOAD_MB = int(os.environ.get("REMOSPEAKER_MAX_UPLOAD_MB", "500"))
SESSION_TTL_SECONDS = 60 * 60 * 12
