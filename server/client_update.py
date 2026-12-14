import hashlib
import time
from pathlib import Path
from typing import Any

from server.config import DIST_DIR

CLIENT_NAME = "RemoSpeakerClient.exe"
CLIENT_VERSION = "1.4.7"

_cache: dict[str, Any] = {
    "mtime": None,
    "size": None,
    "sha256": None,
    "checked_at": 0.0,
}


def client_exe_path() -> Path:
    return DIST_DIR / CLIENT_NAME


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def get_client_build_info(force: bool = False) -> dict[str, Any]:
    path = client_exe_path()
    if not path.exists():
        return {
            "available": False,
            "version": CLIENT_VERSION,
            "sha256": None,
            "size": 0,
            "filename": CLIENT_NAME,
        }
    stat = path.stat()
    now = time.time()
    use_cache = (
        not force
        and _cache["sha256"]
        and _cache["mtime"] == stat.st_mtime
        and _cache["size"] == stat.st_size
        and (now - float(_cache["checked_at"] or 0)) < 30
    )
    if use_cache:
        sha = _cache["sha256"]
    else:
        sha = _file_sha256(path)
        _cache["mtime"] = stat.st_mtime
        _cache["size"] = stat.st_size
        _cache["sha256"] = sha
        _cache["checked_at"] = now
    return {
        "available": True,
        "version": CLIENT_VERSION,
        "sha256": sha,
        "size": stat.st_size,
        "filename": CLIENT_NAME,
        "built_at": stat.st_mtime,
    }


def is_outdated(client_sha256: str | None, client_version: str | None = None) -> bool:
    info = get_client_build_info()
    if not info["available"] or not info["sha256"]:
        return False
    if client_sha256:
        return client_sha256.lower() != str(info["sha256"]).lower()
    if client_version:
        return str(client_version).strip() != str(info["version"]).strip()
    return False
