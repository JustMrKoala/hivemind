import json
import threading
from typing import Any

from server.config import DATA_DIR

PATH = DATA_DIR / "hdmi_schedules.json"
_lock = threading.Lock()


def _read() -> dict[str, Any]:
    if not PATH.exists():
        return {}
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write(data: dict[str, Any]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(PATH)


def get_schedule(client_id: str) -> dict[str, Any] | None:
    with _lock:
        item = _read().get(client_id)
        if not isinstance(item, dict) or not item.get("video_id"):
            return None
        return {
            "video_id": str(item["video_id"]),
            "name": str(item.get("name") or item["video_id"]),
            "armed": True,
        }


def set_schedule(client_id: str, video_id: str, name: str) -> dict[str, Any]:
    with _lock:
        data = _read()
        data[client_id] = {
            "video_id": video_id,
            "name": name,
            "armed": True,
        }
        _write(data)
        return {"video_id": video_id, "name": name, "armed": True}


def clear_schedule(client_id: str) -> None:
    with _lock:
        data = _read()
        data.pop(client_id, None)
        _write(data)


def all_schedules() -> dict[str, dict[str, Any]]:
    with _lock:
        raw = _read()
        out: dict[str, dict[str, Any]] = {}
        for cid, item in raw.items():
            if not isinstance(item, dict) or not item.get("video_id"):
                continue
            out[str(cid)] = {
                "video_id": str(item["video_id"]),
                "name": str(item.get("name") or item["video_id"]),
                "armed": True,
            }
        return out
