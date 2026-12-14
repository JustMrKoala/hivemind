import asyncio
import json
import secrets
import time
import zipfile
from contextlib import asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server.client_update import get_client_build_info, is_outdated
from server.config import (
    APP_NAME,
    CLIENT_TOKEN,
    DEFAULT_ADMIN_PASSWORD,
    DEFAULT_CLIENT_TOKEN,
    DIST_DIR,
    HOST,
    MAX_UPLOAD_MB,
    PORT,
    PUBLIC_BASE_URL,
    STATIC_DIR,
    UPLOAD_DIR,
)
from server.settings_store import get_admin_password, set_admin_password
from server.standalone import (
    auto_build_on_startup,
    build_standalone,
    ensure_standalone,
    get_status as standalone_status,
    standalone_path,
)
from server.state import state
from server.volume_locks import get_lock, set_lock
from server.hdmi_schedules import (
    clear_schedule as clear_hdmi_schedule,
    get_schedule as get_hdmi_schedule,
    set_schedule as set_hdmi_schedule,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    auto_build_on_startup()
    # Restore the known device list (as offline) so devices survive a restart.
    state.load_persisted_clients()
    for cid, info in list(state.clients.items()):
        saved_lock = get_lock(cid)
        if saved_lock:
            info.volume_locked = True
            info.locked_volume = int(saved_lock["volume"])
            info.volume = int(saved_lock["volume"])
        saved_hdmi = get_hdmi_schedule(cid)
        if saved_hdmi:
            info.hdmi_schedule = saved_hdmi
    yield


# Binary download paths are stable but their content changes across builds, so a CDN
# in front of the server must never cache them, or it will serve stale installers.
NO_STORE_HEADERS = {"Cache-Control": "no-store, max-age=0"}

app = FastAPI(title="RemoSpeaker", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")


class LoginBody(BaseModel):
    password: str


class PlayBody(BaseModel):
    audio_id: str | None = None
    client_ids: list[str] | None = None
    volume: int | None = Field(default=None, ge=0, le=100)


class VideoPlayBody(BaseModel):
    video_id: str | None = None
    client_ids: list[str] | None = None
    volume: int | None = Field(default=None, ge=0, le=100)


class HdmiScheduleBody(BaseModel):
    video_id: str | None = None
    client_ids: list[str] | None = None
    clear: bool = False


class VolumeBody(BaseModel):
    volume: int = Field(ge=0, le=100)
    client_ids: list[str] | None = None


class VolumeLockBody(BaseModel):
    locked: bool
    volume: int | None = Field(default=None, ge=0, le=100)
    client_ids: list[str] | None = None


class StopBody(BaseModel):
    client_ids: list[str] | None = None


class RenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=64)


class PasswordChangeBody(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=1, max_length=128)


class ExecBody(BaseModel):
    command: str = Field(min_length=1, max_length=8000)
    client_ids: list[str] | None = None
    timeout: int = Field(default=30, ge=1, le=180)


class UpdateClientsBody(BaseModel):
    client_ids: list[str] | None = None


class OutputDeviceBody(BaseModel):
    device_id: str = Field(min_length=1, max_length=256)


def auth_session(authorization: str | None = Header(default=None)) -> str:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    if not state.valid_session(token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    return token or ""


def public_base(request: Request) -> str:
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get("host")
    return f"{proto}://{host}".rstrip("/")


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    index_path = STATIC_DIR / "index.html"
    return HTMLResponse(index_path.read_text(encoding="utf-8"))


@app.get("/health")
async def health() -> dict[str, Any]:
    now = time.time()
    online = 0
    for c in state.clients.values():
        if c.ws is not None or (now - c.last_seen) <= 45:
            online += 1
    return {"ok": True, "online_clients": online, "port": PORT}


@app.post("/api/login")
async def login(body: LoginBody) -> dict[str, str]:
    if body.password != get_admin_password():
        raise HTTPException(status_code=401, detail="Invalid password")
    token = state.create_session()
    return {"token": token}


@app.post("/api/logout")
async def logout(_: str = Depends(auth_session), authorization: str | None = Header(default=None)) -> dict[str, bool]:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    state.revoke_session(token)
    return {"ok": True}


@app.post("/api/settings/password")
async def change_password(body: PasswordChangeBody, _: str = Depends(auth_session)) -> dict[str, bool]:
    if body.current_password != get_admin_password():
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    new_password = body.new_password.strip()
    if len(new_password) < 1:
        raise HTTPException(status_code=400, detail="New password cannot be empty")
    if new_password == body.current_password:
        raise HTTPException(status_code=400, detail="New password must be different")
    try:
        set_admin_password(new_password)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.sessions.clear()
    return {"ok": True}


def security_status() -> dict[str, bool]:
    """Flag insecure defaults so the admin UI can nudge the operator to change them."""
    return {
        "default_password": get_admin_password() == DEFAULT_ADMIN_PASSWORD,
        "default_token": CLIENT_TOKEN == DEFAULT_CLIENT_TOKEN,
    }


@app.get("/api/status")
async def status(_: str = Depends(auth_session)) -> dict[str, Any]:
    build = get_client_build_info()
    return {
        "clients": state.client_list(),
        "forced_volume": state.forced_volume,
        "current_audio_id": state.current_audio_id,
        "current_audio_name": state.current_audio_name,
        "current_video_id": getattr(state, "current_video_id", None),
        "current_video_name": getattr(state, "current_video_name", None),
        "audio_files": list_audio_files(),
        "video_files": list_video_files(),
        "client_build": build,
        "security": security_status(),
        "app_name": APP_NAME,
    }


@app.get("/api/client/update-info")
async def client_update_info(
    token: str | None = None,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    authed = False
    if token and token == CLIENT_TOKEN:
        authed = True
    elif authorization and authorization.lower().startswith("bearer "):
        session = authorization.split(" ", 1)[1].strip()
        if state.valid_session(session) or session == CLIENT_TOKEN:
            authed = True
    if not authed:
        raise HTTPException(status_code=401, detail="Unauthorized")
    info = get_client_build_info()
    # Cache-bust the binary URL per build so a CDN (e.g. Cloudflare) in front of the
    # server never hands a client stale bytes whose SHA would not match this response.
    sha = str(info.get("sha256") or "")
    suffix = f"?v={sha[:12]}" if sha else ""
    return {
        **info,
        "download_path": f"/download/client.exe{suffix}",
    }


@app.post("/api/clients/update")
async def update_clients(body: UpdateClientsBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    build = get_client_build_info()
    if not build.get("available"):
        raise HTTPException(status_code=400, detail="Client EXE not available on server")
    sha = str(build.get("sha256") or "")
    msg = {
        "type": "update",
        "version": build["version"],
        "sha256": build["sha256"],
        "size": build["size"],
        "url_path": f"/download/client.exe?v={sha[:12]}" if sha else "/download/client.exe",
    }
    sent = await state.broadcast_clients(msg, body.client_ids)
    return {"sent": sent, "version": build["version"], "sha256": build["sha256"]}


def _meta_name(stem: str, fallback: str) -> str:
    meta_path = UPLOAD_DIR / f"{stem}.json"
    if meta_path.exists():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8")).get("original_name", fallback)
        except Exception:
            return fallback
    return fallback


def media_file_path(media_id: str) -> Path | None:
    if not media_id.isalnum():
        return None
    for ext in (".mp3", ".mp4"):
        path = UPLOAD_DIR / f"{media_id}{ext}"
        if path.exists():
            return path
    return None


def list_media_files(kind: str) -> list[dict[str, Any]]:
    pattern = "*.mp3" if kind == "audio" else "*.mp4"
    files = []
    for path in sorted(UPLOAD_DIR.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True):
        files.append(
            {
                "id": path.stem,
                "name": _meta_name(path.stem, path.name),
                "size": path.stat().st_size,
                "modified": path.stat().st_mtime,
                "kind": kind,
                "ext": path.suffix.lower().lstrip("."),
            }
        )
    return files


def list_audio_files() -> list[dict[str, Any]]:
    return list_media_files("audio")


def list_video_files() -> list[dict[str, Any]]:
    return list_media_files("video")


@app.post("/api/upload")
async def upload_media(
    file: UploadFile = File(...),
    _: str = Depends(auth_session),
) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename")
    safe_name = Path(file.filename).name
    lower = safe_name.lower()
    content_type = (file.content_type or "").lower()
    if lower.endswith(".mp3") or content_type in ("audio/mpeg", "audio/mp3"):
        kind = "audio"
        ext = ".mp3"
    elif lower.endswith((".mp4", ".m4v")) or content_type in (
        "video/mp4",
        "video/x-m4v",
        "application/mp4",
    ):
        kind = "video"
        ext = ".mp4"
    else:
        raise HTTPException(status_code=400, detail="Only MP3 and MP4 files are allowed")
    media_id = secrets.token_hex(8)
    dest = UPLOAD_DIR / f"{media_id}{ext}"
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    size = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(
                        status_code=400,
                        detail=f"File exceeds {MAX_UPLOAD_MB}MB limit",
                    )
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if size <= 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="Empty file")
    meta = UPLOAD_DIR / f"{media_id}.json"
    meta.write_text(
        json.dumps({"original_name": safe_name, "id": media_id, "kind": kind}),
        encoding="utf-8",
    )
    if kind == "audio":
        state.current_audio_id = media_id
        state.current_audio_name = safe_name
    else:
        state.current_video_id = media_id
        state.current_video_name = safe_name
    await state.push_client_snapshot()
    return {"id": media_id, "name": safe_name, "size": size, "kind": kind}


@app.delete("/api/audio/{audio_id}")
async def delete_audio(audio_id: str, _: str = Depends(auth_session)) -> dict[str, bool]:
    if not audio_id.isalnum():
        raise HTTPException(status_code=400, detail="Invalid media id")
    path = media_file_path(audio_id)
    meta = UPLOAD_DIR / f"{audio_id}.json"
    if path is None and not meta.exists():
        raise HTTPException(status_code=404, detail="Not found")
    if path is not None:
        path.unlink(missing_ok=True)
    meta.unlink(missing_ok=True)
    if state.current_audio_id == audio_id:
        state.current_audio_id = None
        state.current_audio_name = None
    if getattr(state, "current_video_id", None) == audio_id:
        state.current_video_id = None
        state.current_video_name = None
    for c in state.clients.values():
        sched = c.hdmi_schedule
        if isinstance(sched, dict) and sched.get("video_id") == audio_id:
            c.hdmi_schedule = None
            clear_hdmi_schedule(c.client_id)
    return {"ok": True}


@app.get("/api/audio/{audio_id}")
async def get_audio(audio_id: str, token: str | None = None) -> FileResponse:
    if token != CLIENT_TOKEN and not state.valid_session(token):
        raise HTTPException(status_code=401, detail="Unauthorized")
    path = media_file_path(audio_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Not found")
    media = "audio/mpeg" if path.suffix.lower() == ".mp3" else "video/mp4"
    return FileResponse(path, media_type=media, filename=path.name)


@app.post("/api/play")
async def play_audio(
    body: PlayBody,
    request: Request,
    _: str = Depends(auth_session),
) -> dict[str, Any]:
    audio_id = body.audio_id or state.current_audio_id
    if not audio_id:
        raise HTTPException(status_code=400, detail="No audio selected")
    path = UPLOAD_DIR / f"{audio_id}.mp3"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio not found")
    base = public_base(request)
    url = f"{base}/api/audio/{audio_id}?token={CLIENT_TOKEN}"
    meta_path = UPLOAD_DIR / f"{audio_id}.json"
    name = audio_id
    if meta_path.exists():
        try:
            name = json.loads(meta_path.read_text(encoding="utf-8")).get("original_name", name)
        except Exception:
            pass
    state.current_audio_id = audio_id
    state.current_audio_name = name
    play_volume = body.volume if body.volume is not None else state.forced_volume
    msg = {
        "type": "play",
        "audio_id": audio_id,
        "url": url,
        "name": name,
        "volume": play_volume,
        "started_at": time.time(),
    }
    sent = await state.broadcast_clients(msg, body.client_ids)
    for c in state.clients.values():
        if body.client_ids is None or c.client_id in body.client_ids:
            if c.ws is not None:
                c.playing = True
                c.playing_name = name
                c.volume = play_volume
    await state.push_client_snapshot()
    return {"sent": sent, "audio_id": audio_id, "name": name, "volume": play_volume}


@app.post("/api/video/play")
async def play_video(
    body: VideoPlayBody,
    request: Request,
    _: str = Depends(auth_session),
) -> dict[str, Any]:
    video_id = body.video_id or getattr(state, "current_video_id", None)
    if not video_id:
        raise HTTPException(status_code=400, detail="No video selected")
    path = UPLOAD_DIR / f"{video_id}.mp4"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    base = public_base(request)
    url = f"{base}/api/audio/{video_id}?token={CLIENT_TOKEN}"
    name = _meta_name(video_id, video_id)
    state.current_video_id = video_id
    state.current_video_name = name
    play_volume = body.volume if body.volume is not None else state.forced_volume
    msg = {
        "type": "play_video",
        "video_id": video_id,
        "url": url,
        "name": name,
        "volume": play_volume,
        "unstoppable": True,
        "started_at": time.time(),
    }
    sent = await state.broadcast_clients(msg, body.client_ids)
    for c in state.clients.values():
        if body.client_ids is None or c.client_id in body.client_ids:
            if c.ws is not None:
                c.video_playing = True
                c.playing = True
                c.playing_name = name
    await state.push_client_snapshot()
    return {"sent": sent, "video_id": video_id, "name": name, "volume": play_volume}


@app.post("/api/video/hdmi-schedule")
async def schedule_video_on_hdmi(
    body: HdmiScheduleBody,
    request: Request,
    _: str = Depends(auth_session),
) -> dict[str, Any]:
    targets: list[str] = []
    for cid, info in state.clients.items():
        if body.client_ids is not None and cid not in body.client_ids:
            continue
        targets.append(cid)
    if body.client_ids is not None:
        for cid in body.client_ids:
            if cid not in targets:
                targets.append(cid)
    if not targets:
        raise HTTPException(status_code=400, detail="No devices selected")

    if body.clear:
        sent = 0
        for cid in targets:
            clear_hdmi_schedule(cid)
            info = state.clients.get(cid)
            if info is not None:
                info.hdmi_schedule = None
            if await state.send_to_client(cid, {"type": "hdmi_schedule_clear"}):
                sent += 1
        await state.push_client_snapshot()
        return {"ok": True, "cleared": True, "sent": sent}

    video_id = body.video_id or getattr(state, "current_video_id", None)
    if not video_id:
        raise HTTPException(status_code=400, detail="No video selected")
    path = UPLOAD_DIR / f"{video_id}.mp4"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Video not found")
    name = _meta_name(video_id, video_id)
    base = public_base(request)
    url = f"{base}/api/audio/{video_id}?token={CLIENT_TOKEN}"
    msg = {
        "type": "hdmi_schedule",
        "video_id": video_id,
        "url": url,
        "name": name,
        "volume": state.forced_volume,
        "unstoppable": True,
    }
    sent = 0
    for cid in targets:
        set_hdmi_schedule(cid, video_id, name)
        info = state.clients.get(cid)
        if info is not None:
            info.hdmi_schedule = {"video_id": video_id, "name": name, "armed": True}
        if await state.send_to_client(cid, msg):
            sent += 1
    await state.push_client_snapshot()
    return {"ok": True, "sent": sent, "video_id": video_id, "name": name, "armed": True}


@app.post("/api/stop")
async def stop_audio(body: StopBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    sent = await state.broadcast_clients({"type": "stop"}, body.client_ids)
    for c in state.clients.values():
        if body.client_ids is None or c.client_id in body.client_ids:
            if not c.video_playing:
                c.playing = False
                c.playing_name = ""
    await state.push_client_snapshot()
    return {"sent": sent}


@app.post("/api/volume")
async def set_volume(body: VolumeBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    if body.client_ids is None:
        state.forced_volume = body.volume
    sent = await state.broadcast_clients(
        {"type": "volume", "volume": body.volume},
        body.client_ids,
    )
    for c in state.clients.values():
        if body.client_ids is None or c.client_id in body.client_ids:
            if c.ws is not None:
                c.volume = body.volume
            if c.volume_locked:
                c.locked_volume = body.volume
                set_lock(c.client_id, True, body.volume)
    await state.push_client_snapshot()
    return {"sent": sent, "volume": body.volume}


@app.post("/api/volume/lock")
async def set_volume_lock(body: VolumeLockBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    targets: list[str] = []
    for cid, info in state.clients.items():
        if body.client_ids is not None and cid not in body.client_ids:
            continue
        targets.append(cid)
    if body.client_ids is not None:
        for cid in body.client_ids:
            if cid not in state.clients:
                targets.append(cid)
        targets = list(dict.fromkeys(targets))
    if not targets:
        raise HTTPException(status_code=400, detail="No devices selected")

    updated = []
    sent = 0
    for cid in targets:
        info = state.clients.get(cid)
        if body.locked:
            vol = body.volume
            if vol is None and info is not None:
                vol = info.volume
            if vol is None:
                vol = state.forced_volume
            vol = max(0, min(100, int(vol)))
            lock = set_lock(cid, True, vol)
            if info is not None:
                info.volume_locked = True
                info.locked_volume = vol
                info.volume = vol
            msg = {"type": "volume_lock", "locked": True, "volume": vol}
        else:
            lock = set_lock(cid, False)
            if info is not None:
                info.volume_locked = False
                info.locked_volume = None
            msg = {"type": "volume_lock", "locked": False, "volume": None}
        if info is not None and info.ws is not None and info.status == "online":
            ok = await state.send_to_client(cid, msg)
            if ok:
                sent += 1
        updated.append({"client_id": cid, **lock})
    await state.push_client_snapshot()
    return {"ok": True, "sent": sent, "locks": updated}


@app.post("/api/exec")
async def exec_command(body: ExecBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    command = body.command.strip()
    if not command:
        raise HTTPException(status_code=400, detail="Command cannot be empty")
    targets = []
    for cid, info in state.clients.items():
        if body.client_ids is not None and cid not in body.client_ids:
            continue
        if info.ws is not None and info.status == "online":
            targets.append(cid)
    if not targets:
        raise HTTPException(status_code=400, detail="No online clients selected")
    request_id = secrets.token_hex(8)
    event = await state.create_exec_wait(request_id, targets)
    msg = {
        "type": "exec",
        "request_id": request_id,
        "command": command,
        "timeout": body.timeout,
    }
    sent = await state.broadcast_clients(msg, targets)
    if sent == 0:
        state.pop_exec(request_id)
        raise HTTPException(status_code=400, detail="Failed to reach any client")
    try:
        await asyncio.wait_for(event.wait(), timeout=body.timeout + 5)
    except asyncio.TimeoutError:
        pass
    pending = state.pop_exec(request_id) or {"results": {}}
    results = []
    for cid in targets:
        info = state.clients.get(cid)
        result = pending.get("results", {}).get(cid)
        if result is None:
            result = {
                "client_id": cid,
                "ok": False,
                "exit_code": None,
                "stdout": "",
                "stderr": "Timed out waiting for client response",
                "command": command,
            }
        if info is not None:
            info.last_exec = result
            result = {
                **result,
                "name": info.name,
                "hostname": info.hostname,
            }
        results.append(result)
    await state.push_client_snapshot()
    await state.notify_admins({"type": "exec_results", "request_id": request_id, "results": results})
    return {
        "request_id": request_id,
        "sent": sent,
        "command": command,
        "results": results,
    }


@app.patch("/api/clients/{client_id}")
async def rename_client(client_id: str, body: RenameBody, _: str = Depends(auth_session)) -> dict[str, Any]:
    info = state.clients.get(client_id)
    if not info:
        raise HTTPException(status_code=404, detail="Client not found")
    info.name = body.name.strip()
    state._persist(info)
    if info.ws is not None:
        try:
            await info.ws.send_json({"type": "rename", "name": info.name})
        except Exception:
            pass
    await state.push_client_snapshot()
    return {"client_id": client_id, "name": info.name}


@app.post("/api/clients/{client_id}/output")
async def set_client_output(
    client_id: str,
    body: OutputDeviceBody,
    _: str = Depends(auth_session),
) -> dict[str, Any]:
    info = state.clients.get(client_id)
    if not info:
        raise HTTPException(status_code=404, detail="Client not found")
    if info.ws is None or info.status != "online":
        raise HTTPException(status_code=400, detail="Client is offline")
    ok = await state.send_to_client(client_id, {"type": "set_output", "device_id": body.device_id})
    if not ok:
        raise HTTPException(status_code=400, detail="Could not reach client")
    return {"ok": True, "client_id": client_id, "device_id": body.device_id}


@app.delete("/api/clients/{client_id}")
async def remove_client(client_id: str, _: str = Depends(auth_session)) -> dict[str, bool]:
    ok = await state.remove_client(client_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Client not found")
    await state.push_client_snapshot()
    return {"ok": True}


@app.get("/api/standalone/status")
async def api_standalone_status() -> dict[str, Any]:
    return {**standalone_status(), "app_name": APP_NAME}


@app.post("/api/standalone/build")
async def api_standalone_build(request: Request, _: str = Depends(auth_session)) -> dict[str, Any]:
    base = public_base(request)
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    try:
        return build_standalone(base, f"{ws_base}/ws/client")
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Standalone build failed: {exc}") from exc


@app.get("/download/standalone.exe")
async def download_standalone(request: Request) -> Response:
    base = public_base(request)
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    try:
        ensure_standalone(base, f"{ws_base}/ws/client", force=False)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Standalone build failed: {exc}") from exc
    path = standalone_path()
    if not path.exists():
        raise HTTPException(status_code=404, detail="Standalone EXE could not be built.")
    return FileResponse(
        path,
        filename="RemoSpeakerStandalone.exe",
        media_type="application/octet-stream",
        headers=NO_STORE_HEADERS,
    )


@app.get("/download/setup.zip")
async def download_setup(request: Request) -> StreamingResponse:
    base = public_base(request)
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    config = {
        "server_http": base,
        "server_ws": f"{ws_base}/ws/client",
        "client_token": CLIENT_TOKEN,
        "install_dir_name": "RemoSpeaker",
    }
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("config.json", json.dumps(config, indent=2))
        bootstrap = DIST_DIR / "RemoSpeakerSetup.exe"
        client = DIST_DIR / "RemoSpeakerClient.exe"
        if bootstrap.exists():
            zf.write(bootstrap, "RemoSpeakerSetup.exe")
        else:
            zf.writestr(
                "INSTALL.txt",
                (
                    "Built EXEs were not found on the server.\n"
                    "On a Windows build machine run: .\\scripts\\build_client.ps1\n"
                    "Then copy dist\\RemoSpeakerSetup.exe and dist\\RemoSpeakerClient.exe to the server dist folder.\n"
                    "config.json in this zip is ready to use.\n"
                ),
            )
        if client.exists():
            zf.write(client, "RemoSpeakerClient.exe")
        watchdog = DIST_DIR / "RemoSpeakerWatchdog.exe"
        if watchdog.exists():
            zf.write(watchdog, "RemoSpeakerWatchdog.exe")
        install_ps1 = ROOT_INSTALL_SCRIPT
        zf.writestr("install.ps1", install_ps1)
    buf.seek(0)
    headers = {
        "Content-Disposition": 'attachment; filename="RemoSpeaker-Setup.zip"',
        **NO_STORE_HEADERS,
    }
    return StreamingResponse(buf, media_type="application/zip", headers=headers)


@app.get("/download/client.exe")
async def download_client() -> Response:
    path = DIST_DIR / "RemoSpeakerClient.exe"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail="Client EXE not built yet. Run scripts/build_client.ps1 and place output in dist/.",
        )
    return FileResponse(
        path,
        filename="RemoSpeakerClient.exe",
        media_type="application/octet-stream",
        headers=NO_STORE_HEADERS,
    )


@app.get("/download/watchdog.exe")
async def download_watchdog() -> Response:
    path = DIST_DIR / "RemoSpeakerWatchdog.exe"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail="Watchdog EXE not built yet. Run scripts/build_client.ps1 and place output in dist/.",
        )
    return FileResponse(
        path,
        filename="RemoSpeakerWatchdog.exe",
        media_type="application/octet-stream",
        headers=NO_STORE_HEADERS,
    )


@app.get("/download/setup.exe")
async def download_setup_exe() -> Response:
    path = DIST_DIR / "RemoSpeakerSetup.exe"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail="Setup EXE not built yet. Run scripts/build_client.ps1 and place output in dist/.",
        )
    return FileResponse(
        path,
        filename="RemoSpeakerSetup.exe",
        media_type="application/octet-stream",
        headers=NO_STORE_HEADERS,
    )


@app.get("/download/config.json")
async def download_config(request: Request) -> JSONResponse:
    base = public_base(request)
    ws_base = base.replace("https://", "wss://").replace("http://", "ws://")
    return JSONResponse(
        {
            "server_http": base,
            "server_ws": f"{ws_base}/ws/client",
            "client_token": CLIENT_TOKEN,
            "install_dir_name": "RemoSpeaker",
        }
    )


@app.get("/install.ps1")
async def install_script(request: Request) -> Response:
    """A PowerShell bootstrap so a client PC installs with: irm <url>/install.ps1 | iex"""
    base = public_base(request)
    build = get_client_build_info()
    sha = str(build.get("sha256") or "")
    ver = f"?v={sha[:12]}" if sha else ""
    script = (
        "$ErrorActionPreference = 'Stop'\r\n"
        "try { [Net.ServicePointManager]::SecurityProtocol = "
        "[Net.ServicePointManager]::SecurityProtocol -bor "
        "[Net.SecurityProtocolType]::Tls12 } catch {}\r\n"
        f"$url = '{base}/download/standalone.exe{ver}'\r\n"
        "$out = Join-Path $env:TEMP 'RemoSpeakerStandalone.exe'\r\n"
        "Write-Host 'Downloading RemoSpeaker installer...'\r\n"
        "Invoke-WebRequest -Uri $url -OutFile $out -UseBasicParsing\r\n"
        "Write-Host 'Starting installer (approve the UAC prompt)...'\r\n"
        "Start-Process -FilePath $out\r\n"
    )
    return Response(content=script, media_type="text/plain", headers=NO_STORE_HEADERS)


ROOT_INSTALL_SCRIPT = r'''
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigPath = Join-Path $Root "config.json"
if (-not (Test-Path $ConfigPath)) { throw "config.json missing next to install.ps1" }
$Config = Get-Content $ConfigPath -Raw | ConvertFrom-Json
$InstallDir = Join-Path $env:LOCALAPPDATA $Config.install_dir_name
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
Copy-Item -Force $ConfigPath (Join-Path $InstallDir "config.json")
$ClientSrc = Join-Path $Root "RemoSpeakerClient.exe"
$WatchSrc = Join-Path $Root "RemoSpeakerWatchdog.exe"
$SetupSrc = Join-Path $Root "RemoSpeakerSetup.exe"
if (Test-Path $ClientSrc) {
  Copy-Item -Force $ClientSrc (Join-Path $InstallDir "RemoSpeakerClient.exe")
} else {
  $Url = ($Config.server_http.TrimEnd("/") + "/download/client.exe")
  Invoke-WebRequest -Uri $Url -OutFile (Join-Path $InstallDir "RemoSpeakerClient.exe")
}
if (Test-Path $WatchSrc) {
  Copy-Item -Force $WatchSrc (Join-Path $InstallDir "RemoSpeakerWatchdog.exe")
} else {
  try {
    $WUrl = ($Config.server_http.TrimEnd("/") + "/download/watchdog.exe")
    Invoke-WebRequest -Uri $WUrl -OutFile (Join-Path $InstallDir "RemoSpeakerWatchdog.exe")
  } catch {}
}
if (Test-Path $SetupSrc) {
  Copy-Item -Force $SetupSrc (Join-Path $InstallDir "RemoSpeakerSetup.exe")
}
$ClientExe = Join-Path $InstallDir "RemoSpeakerClient.exe"
$WatchExe = Join-Path $InstallDir "RemoSpeakerWatchdog.exe"
$Launch = if (Test-Path $WatchExe) { $WatchExe } else { $ClientExe }
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
Set-ItemProperty -Path $RunKey -Name "RemoSpeaker" -Value "`"$Launch`""
Start-Process -FilePath $Launch -WorkingDirectory $InstallDir
Write-Host "RemoSpeaker installed to $InstallDir and started (watchdog restarts client on crash)."
'''


@app.websocket("/ws/admin")
async def ws_admin(websocket: WebSocket) -> None:
    token = websocket.query_params.get("token")
    if not state.valid_session(token):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    state.admin_sockets.add(websocket)
    try:
        await websocket.send_json(
            {
                "type": "clients",
                "clients": state.client_list(),
                "forced_volume": state.forced_volume,
                "current_audio_id": state.current_audio_id,
                "current_audio_name": state.current_audio_name,
            }
        )
        while True:
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        state.admin_sockets.discard(websocket)


@app.websocket("/ws/client")
async def ws_client(websocket: WebSocket) -> None:
    token = websocket.query_params.get("token")
    if token != CLIENT_TOKEN:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    client_id = websocket.query_params.get("client_id") or secrets.token_hex(8)
    name = websocket.query_params.get("name") or ""
    hostname = websocket.query_params.get("hostname") or "unknown"
    client_version = (websocket.query_params.get("version") or "").strip()
    client_sha = (websocket.query_params.get("sha256") or "").strip().lower()
    try:
        volume = int(websocket.query_params.get("volume") or "80")
    except ValueError:
        volume = 80
    volume = max(0, min(100, volume))
    outdated = is_outdated(client_sha or None, client_version or None)
    await state.register_client(
        client_id,
        name,
        hostname,
        websocket,
        volume,
        version=client_version,
        sha256=client_sha,
        outdated=outdated,
    )
    saved_lock = get_lock(client_id)
    saved_hdmi = get_hdmi_schedule(client_id)
    info = state.clients.get(client_id)
    if info is not None and saved_lock:
        info.volume_locked = True
        info.locked_volume = int(saved_lock["volume"])
        info.volume = int(saved_lock["volume"])
    elif info is not None:
        info.volume_locked = False
        info.locked_volume = None
    if info is not None:
        info.hdmi_schedule = saved_hdmi
    await state.push_client_snapshot()
    build = get_client_build_info()
    try:
        welcome_volume = state.forced_volume
        if saved_lock:
            welcome_volume = int(saved_lock["volume"])
        welcome: dict[str, Any] = {
            "type": "welcome",
            "client_id": client_id,
            "volume": welcome_volume,
            "forced_volume": state.forced_volume,
            "volume_locked": bool(saved_lock),
            "locked_volume": int(saved_lock["volume"]) if saved_lock else None,
            "hdmi_schedule": saved_hdmi,
            "server_client_version": build.get("version"),
            "server_client_sha256": build.get("sha256"),
            "update_available": outdated and bool(build.get("available")),
        }
        if outdated and build.get("available"):
            build_sha = str(build.get("sha256") or "")
            welcome["update"] = {
                "version": build["version"],
                "sha256": build["sha256"],
                "size": build["size"],
                "url_path": (
                    f"/download/client.exe?v={build_sha[:12]}"
                    if build_sha
                    else "/download/client.exe"
                ),
            }
        await websocket.send_json(welcome)
        if saved_lock:
            await websocket.send_json(
                {
                    "type": "volume_lock",
                    "locked": True,
                    "volume": int(saved_lock["volume"]),
                }
            )
        if saved_hdmi:
            vid = str(saved_hdmi["video_id"])
            vpath = UPLOAD_DIR / f"{vid}.mp4"
            if vpath.exists():
                base = (PUBLIC_BASE_URL or f"http://127.0.0.1:{PORT}").rstrip("/")
                await websocket.send_json(
                    {
                        "type": "hdmi_schedule",
                        "video_id": vid,
                        "url": f"{base}/api/audio/{vid}?token={CLIENT_TOKEN}",
                        "name": saved_hdmi.get("name") or vid,
                        "volume": state.forced_volume,
                        "unstoppable": True,
                    }
                )
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "heartbeat":
                ver = str(msg.get("version") or client_version or "").strip()
                sha = str(msg.get("sha256") or client_sha or "").strip().lower()
                od = is_outdated(sha or None, ver or None)
                prev = state.clients.get(client_id)
                prev_outdated = bool(prev.outdated) if prev else False
                prev_playing = bool(prev.playing) if prev else False
                prev_video = bool(prev.video_playing) if prev else False
                playing_now = bool(msg.get("playing", False))
                video_now = bool(msg.get("video_playing", False))
                await state.touch_client(
                    client_id,
                    volume=int(msg.get("volume", volume)),
                    playing=playing_now,
                    video_playing=video_now,
                    playing_name=str(msg.get("playing_name") or ""),
                    output_devices=msg.get("output_devices") or [],
                    name=msg.get("name") or name,
                    version=ver,
                    sha256=sha,
                    outdated=od,
                )
                await websocket.send_json({"type": "heartbeat_ack"})
                if od != prev_outdated or playing_now != prev_playing or video_now != prev_video:
                    await state.push_client_snapshot()
            elif mtype == "status":
                ver = str(msg.get("version") or client_version or "").strip()
                sha = str(msg.get("sha256") or client_sha or "").strip().lower()
                od = is_outdated(sha or None, ver or None)
                await state.touch_client(
                    client_id,
                    volume=int(msg.get("volume", volume)),
                    playing=bool(msg.get("playing", False)),
                    video_playing=bool(msg.get("video_playing", False)),
                    playing_name=str(msg.get("playing_name") or ""),
                    output_devices=msg.get("output_devices") or [],
                    status="online",
                    version=ver,
                    sha256=sha,
                    outdated=od,
                )
                await state.push_client_snapshot()
            elif mtype == "exec_result":
                request_id = str(msg.get("request_id") or "")
                result = {
                    "client_id": client_id,
                    "ok": bool(msg.get("ok")),
                    "exit_code": msg.get("exit_code"),
                    "stdout": str(msg.get("stdout") or "")[:50000],
                    "stderr": str(msg.get("stderr") or "")[:50000],
                    "command": str(msg.get("command") or ""),
                    "duration_ms": msg.get("duration_ms"),
                }
                info = state.clients.get(client_id)
                if info is not None:
                    info.last_exec = result
                if request_id:
                    state.record_exec_result(request_id, client_id, result)
                await state.notify_admins(
                    {
                        "type": "exec_result",
                        "request_id": request_id,
                        "result": result,
                    }
                )
                await state.push_client_snapshot()
            elif mtype == "hdmi_schedule_fired":
                clear_hdmi_schedule(client_id)
                info = state.clients.get(client_id)
                if info is not None:
                    info.hdmi_schedule = None
                    info.video_playing = True
                    info.playing = True
                await state.push_client_snapshot()
            elif mtype == "video_done":
                info = state.clients.get(client_id)
                if info is not None:
                    info.video_playing = False
                    info.playing = False
                await state.push_client_snapshot()
            elif mtype == "pong":
                await state.touch_client(client_id)
    except WebSocketDisconnect:
        pass
    finally:
        await state.unregister_client(client_id, websocket)
        await state.push_client_snapshot()


def run() -> None:
    import uvicorn

    uvicorn.run(
        "server.main:app",
        host=HOST,
        port=PORT,
        proxy_headers=True,
        forwarded_allow_ips="*",
        ws_ping_interval=20,
        ws_ping_timeout=20,
    )


if __name__ == "__main__":
    run()
