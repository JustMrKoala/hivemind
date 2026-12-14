import asyncio
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocket

from server.clients_store import all_clients as all_persisted_clients
from server.clients_store import remove_client as remove_persisted_client
from server.clients_store import save_client as save_persisted_client


@dataclass
class ClientInfo:
    client_id: str
    name: str
    hostname: str
    connected_at: float
    last_seen: float
    volume: int = 80
    status: str = "online"
    playing: bool = False
    playing_name: str = ""
    output_devices: list[dict[str, Any]] = field(default_factory=list)
    last_exec: dict[str, Any] | None = None
    version: str = ""
    sha256: str = ""
    outdated: bool = False
    volume_locked: bool = False
    locked_volume: int | None = None
    video_playing: bool = False
    hdmi_schedule: dict[str, Any] | None = None
    ws: WebSocket | None = field(default=None, repr=False)


class AppState:
    def __init__(self) -> None:
        self.clients: dict[str, ClientInfo] = {}
        self.admin_sockets: set[WebSocket] = set()
        self.sessions: dict[str, float] = {}
        self.current_audio_id: str | None = None
        self.current_audio_name: str | None = None
        self.current_video_id: str | None = None
        self.current_video_name: str | None = None
        self.forced_volume: int = 80
        self.lock = asyncio.Lock()
        self.pending_exec: dict[str, dict[str, Any]] = {}

    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        self.sessions[token] = time.time()
        return token

    def valid_session(self, token: str | None) -> bool:
        if not token:
            return False
        created = self.sessions.get(token)
        if created is None:
            return False
        if time.time() - created > 60 * 60 * 12:
            self.sessions.pop(token, None)
            return False
        return True

    def revoke_session(self, token: str | None) -> None:
        if token:
            self.sessions.pop(token, None)

    async def register_client(
        self,
        client_id: str,
        name: str,
        hostname: str,
        ws: WebSocket,
        volume: int = 80,
        version: str = "",
        sha256: str = "",
        outdated: bool = False,
    ) -> ClientInfo:
        async with self.lock:
            prev = self.clients.get(client_id)
            info = ClientInfo(
                client_id=client_id,
                name=name or (prev.name if prev else "") or hostname or client_id,
                hostname=hostname or "unknown",
                connected_at=time.time(),
                last_seen=time.time(),
                volume=volume if prev is None else prev.volume,
                status="online",
                playing=False,
                last_exec=prev.last_exec if prev else None,
                version=version or (prev.version if prev else "") or "",
                sha256=sha256 or (prev.sha256 if prev else "") or "",
                outdated=outdated,
                volume_locked=bool(prev.volume_locked) if prev else False,
                locked_volume=prev.locked_volume if prev else None,
                video_playing=False,
                hdmi_schedule=prev.hdmi_schedule if prev else None,
                ws=ws,
            )
            self.clients[client_id] = info
        self._persist(info)
        return info

    def _persist(self, info: "ClientInfo") -> None:
        try:
            save_persisted_client(
                info.client_id,
                {
                    "name": info.name,
                    "hostname": info.hostname,
                    "version": info.version,
                    "sha256": info.sha256,
                    "volume": info.volume,
                    "last_seen": info.last_seen,
                    "connected_at": info.connected_at,
                },
            )
        except Exception:
            pass

    def load_persisted_clients(self) -> None:
        """Restore known devices (as offline) so they survive a server restart."""
        for cid, data in all_persisted_clients().items():
            if cid in self.clients:
                continue
            try:
                self.clients[cid] = ClientInfo(
                    client_id=cid,
                    name=data.get("name") or data.get("hostname") or cid,
                    hostname=data.get("hostname") or "unknown",
                    connected_at=float(data.get("connected_at") or 0.0),
                    last_seen=float(data.get("last_seen") or 0.0),
                    volume=int(data.get("volume") or 80),
                    status="offline",
                    version=str(data.get("version") or ""),
                    sha256=str(data.get("sha256") or ""),
                    ws=None,
                )
            except Exception:
                continue

    async def unregister_client(self, client_id: str, ws: WebSocket | None = None) -> None:
        async with self.lock:
            info = self.clients.get(client_id)
            if not info:
                return
            if ws is not None and info.ws is not None and info.ws is not ws:
                return
            info.status = "offline"
            info.ws = None
            info.playing = False
            info.video_playing = False
            info.playing_name = ""
            info.last_seen = time.time()
        self._persist(info)

    async def touch_client(self, client_id: str, **kwargs: Any) -> None:
        async with self.lock:
            info = self.clients.get(client_id)
            if not info:
                return
            info.last_seen = time.time()
            for key, value in kwargs.items():
                if hasattr(info, key) and key not in ("ws", "client_id"):
                    setattr(info, key, value)

    def client_list(self) -> list[dict[str, Any]]:
        now = time.time()
        items = []
        for c in self.clients.values():
            recent = (now - c.last_seen) <= 45
            online = (c.ws is not None) or recent
            items.append(
                {
                    "client_id": c.client_id,
                    "name": c.name,
                    "hostname": c.hostname,
                    "volume": c.volume,
                    "status": "online" if online else "offline",
                    "playing": c.playing if online else False,
                    "playing_name": (c.playing_name if (online and c.playing) else ""),
                    "output_devices": (c.output_devices if online else []),
                    "last_seen": c.last_seen,
                    "connected_at": c.connected_at,
                    "idle_seconds": int(now - c.last_seen),
                    "last_exec": c.last_exec,
                    "version": c.version or "",
                    "sha256": c.sha256 or "",
                    "outdated": bool(c.outdated) if online else False,
                    "volume_locked": bool(c.volume_locked),
                    "locked_volume": c.locked_volume if c.volume_locked else None,
                    "video_playing": bool(c.video_playing) if online else False,
                    "hdmi_schedule": c.hdmi_schedule,
                }
            )
        items.sort(key=lambda x: (x["status"] != "online", x["name"].lower()))
        return items

    async def broadcast_clients(
        self,
        message: dict[str, Any],
        client_ids: list[str] | None = None,
    ) -> int:
        sent = 0
        targets = []
        async with self.lock:
            for cid, info in self.clients.items():
                if client_ids is not None and cid not in client_ids:
                    continue
                if info.ws is not None and info.status == "online":
                    targets.append((cid, info.ws))
        dead: list[str] = []
        for cid, ws in targets:
            try:
                await ws.send_json(message)
                sent += 1
            except Exception:
                dead.append(cid)
        for cid in dead:
            await self.unregister_client(cid)
        return sent

    async def send_to_client(self, client_id: str, message: dict[str, Any]) -> bool:
        info = self.clients.get(client_id)
        if not info or info.ws is None or info.status != "online":
            return False
        try:
            await info.ws.send_json(message)
            return True
        except Exception:
            await self.unregister_client(client_id)
            return False

    async def notify_admins(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self.admin_sockets):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.admin_sockets.discard(ws)

    async def push_client_snapshot(self) -> None:
        await self.notify_admins(
            {
                "type": "clients",
                "clients": self.client_list(),
                "forced_volume": self.forced_volume,
                "current_audio_id": self.current_audio_id,
                "current_audio_name": self.current_audio_name,
            }
        )

    async def create_exec_wait(
        self,
        request_id: str,
        expected_ids: list[str],
    ) -> asyncio.Event:
        event = asyncio.Event()
        self.pending_exec[request_id] = {
            "event": event,
            "expected": set(expected_ids),
            "results": {},
            "created": time.time(),
        }
        return event

    def record_exec_result(self, request_id: str, client_id: str, result: dict[str, Any]) -> None:
        pending = self.pending_exec.get(request_id)
        if not pending:
            return
        pending["results"][client_id] = result
        if set(pending["results"].keys()) >= pending["expected"]:
            pending["event"].set()

    def pop_exec(self, request_id: str) -> dict[str, Any] | None:
        return self.pending_exec.pop(request_id, None)

    async def remove_client(self, client_id: str) -> bool:
        async with self.lock:
            if client_id not in self.clients:
                return False
            info = self.clients.pop(client_id)
            if info.ws is not None:
                try:
                    await info.ws.close()
                except Exception:
                    pass
        remove_persisted_client(client_id)
        return True


state = AppState()


def new_client_id() -> str:
    return str(uuid.uuid4())
