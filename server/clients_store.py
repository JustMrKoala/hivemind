import json
import threading
from typing import Any

from server.config import DATA_DIR

PATH = DATA_DIR / "clients.json"
_lock = threading.Lock()

# Fields persisted per client so a device survives a server restart. Runtime-only
# state (websocket, playing, output_devices) is never stored.
_FIELDS = ("name", "hostname", "version", "sha256", "volume", "last_seen", "connected_at")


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


def save_client(client_id: str, info: dict[str, Any]) -> None:
    if not client_id:
        return
    record = {k: info.get(k) for k in _FIELDS if info.get(k) is not None}
    with _lock:
        data = _read()
        existing = data.get(client_id)
        if isinstance(existing, dict):
            existing.update(record)
            data[client_id] = existing
        else:
            data[client_id] = record
        _write(data)


def remove_client(client_id: str) -> None:
    with _lock:
        data = _read()
        if client_id in data:
            data.pop(client_id, None)
            _write(data)


def all_clients() -> dict[str, dict[str, Any]]:
    with _lock:
        raw = _read()
        out: dict[str, dict[str, Any]] = {}
        for cid, item in raw.items():
            if isinstance(item, dict):
                out[str(cid)] = item
        return out
