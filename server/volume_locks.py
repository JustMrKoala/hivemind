import json
import threading
from pathlib import Path
from typing import Any

from server.config import DATA_DIR

LOCKS_PATH = DATA_DIR / "volume_locks.json"
_lock = threading.Lock()


def _read() -> dict[str, Any]:
    if not LOCKS_PATH.exists():
        return {}
    try:
        data = json.loads(LOCKS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(data: dict[str, Any]) -> None:
    LOCKS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCKS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(LOCKS_PATH)


def get_lock(client_id: str) -> dict[str, Any] | None:
    with _lock:
        item = _read().get(client_id)
        if not isinstance(item, dict) or not item.get("locked"):
            return None
        try:
            volume = int(item.get("volume", 80))
        except (TypeError, ValueError):
            volume = 80
        return {"locked": True, "volume": max(0, min(100, volume))}


def set_lock(client_id: str, locked: bool, volume: int | None = None) -> dict[str, Any]:
    with _lock:
        data = _read()
        if not locked:
            data.pop(client_id, None)
            _write(data)
            return {"locked": False, "volume": None}
        try:
            vol = int(volume if volume is not None else 80)
        except (TypeError, ValueError):
            vol = 80
        vol = max(0, min(100, vol))
        data[client_id] = {"locked": True, "volume": vol}
        _write(data)
        return {"locked": True, "volume": vol}


def all_locks() -> dict[str, dict[str, Any]]:
    with _lock:
        raw = _read()
        out: dict[str, dict[str, Any]] = {}
        for cid, item in raw.items():
            if not isinstance(item, dict) or not item.get("locked"):
                continue
            try:
                vol = int(item.get("volume", 80))
            except (TypeError, ValueError):
                vol = 80
            out[str(cid)] = {"locked": True, "volume": max(0, min(100, vol))}
        return out
