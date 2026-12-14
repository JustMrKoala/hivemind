import json
import threading
import time
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from server.client_update import CLIENT_VERSION, get_client_build_info
from server.config import CLIENT_TOKEN, DATA_DIR, DIST_DIR, PUBLIC_BASE_URL

PKG_START = b"RS_PKG_START_V1"
PKG_END = b"RS_PKG_END_V1"
STANDALONE_NAME = "RemoSpeakerStandalone.exe"
META_NAME = "standalone_meta.json"
SETUP_NAME = "RemoSpeakerSetup.exe"
CLIENT_NAME = "RemoSpeakerClient.exe"
OUTPUT_DIR = DATA_DIR / "standalone"

_lock = threading.Lock()
_build_state: dict[str, Any] = {
    "building": False,
    "phase": "idle",
    "steps": [],
    "error": None,
    "last_result": None,
}


def standalone_path() -> Path:
    return OUTPUT_DIR / STANDALONE_NAME


def meta_path() -> Path:
    return OUTPUT_DIR / META_NAME


def base_exes_ready() -> dict[str, bool]:
    return {
        "setup": (DIST_DIR / SETUP_NAME).exists(),
        "client": (DIST_DIR / CLIENT_NAME).exists(),
    }


def _push_step(message: str, phase: str | None = None) -> None:
    if phase:
        _build_state["phase"] = phase
    _build_state["steps"].append({"time": time.time(), "message": message})
    if len(_build_state["steps"]) > 40:
        _build_state["steps"] = _build_state["steps"][-40:]


def get_status() -> dict[str, Any]:
    path = standalone_path()
    meta: dict[str, Any] = {}
    if meta_path().exists():
        try:
            meta = json.loads(meta_path().read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    ready = path.exists() and path.stat().st_size > 1024
    bases = base_exes_ready()
    return {
        "ready": ready,
        "filename": STANDALONE_NAME if ready else None,
        "size": path.stat().st_size if ready else 0,
        "built_at": meta.get("built_at"),
        "server_http": meta.get("server_http"),
        "server_ws": meta.get("server_ws"),
        "base_setup_ready": bases["setup"],
        "base_client_ready": bases["client"],
        "can_build": bases["setup"] and bases["client"],
        "building": _build_state["building"],
        "phase": _build_state["phase"],
        "steps": list(_build_state["steps"]),
        "error": _build_state["error"],
        "auto_url": PUBLIC_BASE_URL or None,
    }


def needs_rebuild(server_http: str) -> bool:
    path = standalone_path()
    if not path.exists() or path.stat().st_size < 1024:
        return True
    if not meta_path().exists():
        return True
    try:
        meta = json.loads(meta_path().read_text(encoding="utf-8"))
    except Exception:
        return True
    return (meta.get("server_http") or "").rstrip("/") != server_http.rstrip("/")


def build_standalone(server_http: str, server_ws: str) -> dict[str, Any]:
    with _lock:
        _build_state["building"] = True
        _build_state["error"] = None
        _build_state["steps"] = []
        _build_state["phase"] = "starting"
        try:
            return _build_standalone_unlocked(server_http, server_ws)
        except Exception as exc:
            _build_state["error"] = str(exc)
            _build_state["phase"] = "failed"
            _push_step(f"Failed: {exc}", "failed")
            raise
        finally:
            _build_state["building"] = False


def _build_standalone_unlocked(server_http: str, server_ws: str) -> dict[str, Any]:
    _push_step("Starting standalone build…", "starting")
    setup = DIST_DIR / SETUP_NAME
    client = DIST_DIR / CLIENT_NAME

    _push_step(f"Checking {SETUP_NAME}", "checking")
    if not setup.exists():
        raise FileNotFoundError(f"{SETUP_NAME} missing in dist/")
    _push_step(f"Found setup ({setup.stat().st_size} bytes)")

    _push_step(f"Checking {CLIENT_NAME}", "checking")
    if not client.exists():
        raise FileNotFoundError(f"{CLIENT_NAME} missing in dist/")
    _push_step(f"Found client ({client.stat().st_size} bytes)")

    config = {
        "server_http": server_http.rstrip("/"),
        "server_ws": server_ws.rstrip("/"),
        "client_token": CLIENT_TOKEN,
        "install_dir_name": "RemoSpeaker",
    }
    _push_step(f"Baking config for {config['server_http']}", "packing")

    payload = BytesIO()
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("config.json", json.dumps(config, indent=2))
        zf.write(client, CLIENT_NAME)
        watchdog = DIST_DIR / "RemoSpeakerWatchdog.exe"
        if watchdog.exists():
            zf.write(watchdog, "RemoSpeakerWatchdog.exe")
            _push_step("Embedded watchdog into payload")
    payload_bytes = payload.getvalue()
    _push_step(f"Packed payload ({len(payload_bytes)} bytes)")

    _push_step("Reading setup base EXE", "assembling")
    setup_bytes = setup.read_bytes()
    if PKG_START in setup_bytes:
        setup_bytes = setup_bytes[: setup_bytes.find(PKG_START)]
        _push_step("Stripped previous embedded package from setup base")

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = standalone_path()
    tmp = out.with_suffix(".tmp")
    blob = setup_bytes + PKG_START + payload_bytes + PKG_END
    _push_step(f"Writing {STANDALONE_NAME} ({len(blob)} bytes)", "writing")
    tmp.write_bytes(blob)
    tmp.replace(out)

    build = get_client_build_info(force=True)
    meta = {
        "built_at": time.time(),
        "server_http": config["server_http"],
        "server_ws": config["server_ws"],
        "size": out.stat().st_size,
        "filename": STANDALONE_NAME,
        "client_version": CLIENT_VERSION,
        "client_sha256": build.get("sha256"),
    }
    meta_path().write_text(json.dumps(meta, indent=2), encoding="utf-8")
    _push_step("Standalone ready", "ready")
    _build_state["phase"] = "ready"
    result = get_status()
    _build_state["last_result"] = result
    return result


def ensure_standalone(server_http: str, server_ws: str | None = None, force: bool = False) -> dict[str, Any]:
    server_http = server_http.rstrip("/")
    if not server_ws:
        ws_base = server_http.replace("https://", "wss://").replace("http://", "ws://")
        server_ws = f"{ws_base}/ws/client"
    if not force and not needs_rebuild(server_http):
        status = get_status()
        if status["ready"]:
            return status
    return build_standalone(server_http, server_ws)


def auto_build_on_startup() -> None:
    url = (PUBLIC_BASE_URL or "").rstrip("/")
    if not url:
        _push_step("No REMOSPEAKER_PUBLIC_URL set; standalone will auto-build on first download", "idle")
        _build_state["phase"] = "idle"
        return
    bases = base_exes_ready()
    if not (bases["setup"] and bases["client"]):
        _push_step("Base EXEs missing in dist/; cannot auto-build standalone", "failed")
        _build_state["phase"] = "failed"
        _build_state["error"] = "Base EXEs missing"
        return
    ws_base = url.replace("https://", "wss://").replace("http://", "ws://")
    try:
        ensure_standalone(url, f"{ws_base}/ws/client", force=True)
        _push_step(f"Auto-built standalone for {url}", "ready")
    except Exception as exc:
        _build_state["error"] = str(exc)
        _build_state["phase"] = "failed"
        _push_step(f"Startup auto-build failed: {exc}", "failed")
