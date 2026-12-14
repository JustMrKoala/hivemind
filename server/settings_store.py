import json
import os
import threading
from pathlib import Path

from server.config import DATA_DIR, DEFAULT_ADMIN_PASSWORD

SETTINGS_PATH = DATA_DIR / "settings.json"
_lock = threading.Lock()


def _read() -> dict:
    if not SETTINGS_PATH.exists():
        return {}
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(SETTINGS_PATH)


def get_admin_password() -> str:
    with _lock:
        data = _read()
        stored = data.get("admin_password")
        if isinstance(stored, str) and stored:
            return stored
    env = os.environ.get("REMOSPEAKER_ADMIN_PASSWORD", "").strip()
    if env:
        return env
    return DEFAULT_ADMIN_PASSWORD


def set_admin_password(password: str) -> None:
    password = password.strip()
    if not password:
        raise ValueError("Password cannot be empty")
    with _lock:
        data = _read()
        data["admin_password"] = password
        _write(data)
