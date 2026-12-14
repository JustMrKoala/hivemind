import hashlib
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path
from urllib.parse import quote

import requests
import websocket

INSTALL_NAME = "RemoSpeaker"
APP_NAME = "RemoSpeakerClient"
CLIENT_EXE_NAME = "RemoSpeakerClient.exe"
UPDATE_CHECK_SECONDS = 300

_CLIENT_DIR = Path(__file__).resolve().parent
if str(_CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(_CLIENT_DIR))

try:
    from version import CLIENT_VERSION
except Exception:
    CLIENT_VERSION = "1.4.7"


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def default_install_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(local) / INSTALL_NAME


def load_config() -> dict:
    candidates = [
        app_dir() / "config.json",
        default_install_dir() / "config.json",
        Path.cwd() / "config.json",
    ]
    for path in candidates:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            data["_config_path"] = str(path)
            return data
    env_http = os.environ.get("REMOSPEAKER_SERVER_HTTP", "").rstrip("/")
    env_ws = os.environ.get("REMOSPEAKER_SERVER_WS", "")
    env_token = os.environ.get("REMOSPEAKER_CLIENT_TOKEN", "remo-client-secret")
    if env_http and env_ws:
        return {
            "server_http": env_http,
            "server_ws": env_ws,
            "client_token": env_token,
            "install_dir_name": INSTALL_NAME,
        }
    raise FileNotFoundError(
        "config.json not found. Place config.json next to the client or install via setup."
    )


def machine_id_path() -> Path:
    return default_install_dir() / "machine_id.txt"


def get_client_id() -> str:
    path = machine_id_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = str(uuid.uuid4())
    path.write_text(value, encoding="utf-8")
    return value


def get_hostname() -> str:
    try:
        return socket.gethostname()
    except Exception:
        return "unknown"


def local_exe_path() -> Path | None:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def local_sha256() -> str:
    path = local_exe_path()
    if path is None or not path.exists():
        return ""
    try:
        return file_sha256(path)
    except Exception:
        return ""


def _no_window_flags() -> int:
    if os.name != "nt":
        return 0
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
    return flags


class MciPlayer:
    _alias_seq = 0
    _alias_lock = threading.Lock()

    def __init__(self) -> None:
        import ctypes

        self._winmm = ctypes.windll.winmm
        self._buf = ctypes.create_unicode_buffer(512)
        self._open = False
        with MciPlayer._alias_lock:
            MciPlayer._alias_seq += 1
            self.alias = f"remo{MciPlayer._alias_seq}"

    def _cmd(self, command: str) -> int:
        self._buf.value = ""
        return int(self._winmm.mciSendStringW(command, self._buf, 511, None))

    def close(self) -> None:
        if self._open:
            self._cmd(f"stop {self.alias}")
            self._cmd(f"close {self.alias}")
            self._open = False
        else:
            self._cmd(f"close {self.alias}")

    def open(self, path: str) -> None:
        self.close()
        safe = path.replace("\\", "\\\\").replace('"', "")
        err = self._cmd(f'open "{safe}" type mpegvideo alias {self.alias}')
        if err != 0:
            err = self._cmd(f'open "{safe}" type mpegvideo alias {self.alias} wait')
        if err != 0:
            err = self._cmd(f'open "{safe}" alias {self.alias}')
        if err != 0:
            raise RuntimeError(f"MCI open failed ({err}) for {path}")
        self._open = True

    def play(self) -> None:
        err = self._cmd(f"play {self.alias}")
        if err != 0:
            err = self._cmd(f"play {self.alias} from 0")
        if err != 0:
            raise RuntimeError(f"MCI play failed ({err})")

    def stop(self) -> None:
        if self._open:
            rc = self._cmd(f"stop {self.alias}")
            log_line(f"mci stop alias={self.alias} rc={rc}")
        self.close()

    def set_volume(self, percent: int) -> None:
        if not self._open:
            return
        percent = max(0, min(100, int(percent)))
        level = int(percent * 10)
        self._cmd(f"setaudio {self.alias} volume to {level}")

    def is_playing(self) -> bool:
        if not self._open:
            return False
        self._buf.value = ""
        self._cmd(f"status {self.alias} mode")
        mode = (self._buf.value or "").strip().lower()
        return mode == "playing"


class VolumeLock:
    def __init__(self, audio: "AudioEngine") -> None:
        self.audio = audio
        self._lock = threading.Lock()
        self._locked = False
        self._volume = 80
        self._enforcer = None
        try:
            import volume_win

            try:
                volume_win.set_logger(log_line)
            except Exception:
                pass
            self._enforcer = volume_win.get_enforcer()
        except Exception as exc:
            log_line(f"volume enforcer unavailable: {exc}")
            self._enforcer = None
        self._load_local()

    def _state_path(self) -> Path:
        return default_install_dir() / "volume_lock.json"

    def _load_local(self) -> None:
        path = self._state_path()
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data.get("locked"):
                return
            vol = int(data.get("volume", 80))
            self.set_lock(True, vol, persist=False)
            log_line(f"volume lock restored locally at {vol}%")
        except Exception as exc:
            log_line(f"volume lock load failed: {exc}")

    def _save_local(self) -> None:
        path = self._state_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                locked = self._locked
                volume = int(self._volume)
            if not locked:
                path.unlink(missing_ok=True)
                return
            path.write_text(
                json.dumps({"locked": True, "volume": volume}, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            log_line(f"volume lock save failed: {exc}")

    @property
    def locked(self) -> bool:
        with self._lock:
            return self._locked

    @property
    def volume(self) -> int:
        with self._lock:
            return int(self._volume)

    def _apply_system_volume(self, percent: int) -> None:
        try:
            import volume_win

            ok = volume_win.set_master_volume_percent(percent)
            if not ok:
                volume_win.clear_endpoint_cache()
                ok = volume_win.set_master_volume_percent(percent)
            if not ok:
                log_line(f"system volume apply failed target={percent}")
                return
            actual = volume_win.get_master_volume_percent()
            if actual is not None and abs(int(actual) - int(percent)) >= 2:
                volume_win.clear_endpoint_cache()
                volume_win.set_master_volume_percent(percent)
                actual = volume_win.get_master_volume_percent()
            log_line(
                f"system volume applied target={percent}"
                + (f" actual={actual}" if actual is not None else "")
            )
        except Exception as exc:
            log_line(f"system volume apply error: {exc}")

    def _apply_player_volume(self, percent: int) -> None:
        self.audio._volume = percent
        self.audio._post(("setvol", percent))

    def set_lock(self, locked: bool, volume: int | None = None, persist: bool = True) -> None:
        with self._lock:
            self._locked = bool(locked)
            if volume is not None:
                self._volume = max(0, min(100, int(volume)))
            target = self._volume
            is_locked = self._locked
        if self._enforcer is not None:
            try:
                self._enforcer.set_lock(is_locked, target)
            except Exception as exc:
                log_line(f"volume enforcer failed: {exc}")
        self._apply_system_volume(target)
        self._apply_player_volume(target)
        if persist:
            self._save_local()
        log_line(f"volume lock client-side {'on' if is_locked else 'off'} target={target}")

    def update_target(self, volume: int) -> None:
        with self._lock:
            self._volume = max(0, min(100, int(volume)))
            target = self._volume
            is_locked = self._locked
        if not is_locked:
            self._apply_system_volume(target)
            self._apply_player_volume(target)
            return
        if self._enforcer is not None:
            try:
                if not self._enforcer.locked:
                    self._enforcer.set_lock(True, target)
                else:
                    self._enforcer.update_target(target)
            except Exception as exc:
                log_line(f"volume enforcer update failed: {exc}")
                self._apply_system_volume(target)
        else:
            self._apply_system_volume(target)
        self._apply_player_volume(target)
        self._save_local()


class AudioEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._volume = 80
        self._playing = False
        self._players: list[tuple[MciPlayer, str]] = []  # only touched by the MCI worker thread
        self._play_gen = 0
        self._supports_playback = os.name == "nt"
        self._cmd_q: "queue.Queue" = queue.Queue()
        self.volume_lock = VolumeLock(self)
        self._worker: threading.Thread | None = None
        if self._supports_playback:
            self._worker = threading.Thread(target=self._mci_loop, name="RemoMci", daemon=True)
            self._worker.start()

    def _post(self, item: tuple) -> None:
        if self._supports_playback:
            self._cmd_q.put(item)

    @property
    def playing(self) -> bool:
        with self._lock:
            return self._playing

    @property
    def volume_percent(self) -> int:
        if self.volume_lock.locked:
            return self.volume_lock.volume
        return int(self._volume)

    def set_volume(self, percent: int, apply_system: bool = False) -> None:
        percent = max(0, min(100, int(percent)))
        if self.volume_lock.locked and not apply_system:
            percent = self.volume_lock.volume
        self._volume = percent
        self._post(("setvol", percent))
        if not apply_system:
            return
        if self.volume_lock.locked:
            self.volume_lock.update_target(percent)
            return
        self.volume_lock._apply_system_volume(percent)

    def stop(self) -> None:
        with self._lock:
            self._play_gen += 1
        self._post(("stop",))

    def _remove_file(self, path: str) -> None:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass

    def play_url(self, url: str, volume: int | None = None) -> None:
        if not self._supports_playback:
            raise RuntimeError("Audio playback requires Windows")
        with self._lock:
            gen = self._play_gen
        if volume is not None:
            self.set_volume(volume, apply_system=False)
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        with self._lock:
            if gen != self._play_gen:
                return
            vol = int(self._volume)
        fd, path = tempfile.mkstemp(prefix="remo_", suffix=".mp3")
        os.close(fd)
        try:
            with open(path, "wb") as f:
                f.write(response.content)
        except Exception:
            self._remove_file(path)
            raise
        with self._lock:
            if gen != self._play_gen:
                self._remove_file(path)
                return
        # MCI device aliases are owned by the thread that opened them, so every MCI
        # call (open, play, stop, set volume) must run on one dedicated thread.
        self._post(("play", path, vol, gen))

    def _mci_loop(self) -> None:
        while True:
            try:
                item = self._cmd_q.get(timeout=1.0)
            except queue.Empty:
                self._sweep()
                continue
            op = item[0]
            try:
                if op == "play":
                    _, path, vol, gen = item
                    with self._lock:
                        current = self._play_gen
                    if gen != current:
                        self._remove_file(path)
                    else:
                        self._do_play(path, vol)
                elif op == "stop":
                    self._do_stop_all()
                elif op == "setvol":
                    self._do_setvol(int(item[1]))
                elif op == "quit":
                    break
            except Exception as exc:
                log_line(f"mci worker error op={op}: {exc}")

    def _do_play(self, path: str, volume: int) -> None:
        self._sweep()
        player = MciPlayer()
        try:
            player.open(path)
            player.set_volume(volume)
            player.play()
            self._players.append((player, path))
            with self._lock:
                self._playing = True
            log_line("mci play started")
        except Exception as exc:
            try:
                player.close()
            except Exception:
                pass
            self._remove_file(path)
            log_line(f"mci play error: {exc}")

    def _do_stop_all(self) -> None:
        count = len(self._players)
        for player, path in self._players:
            try:
                player.stop()
            except Exception:
                pass
            self._remove_file(path)
        self._players = []
        with self._lock:
            self._playing = False
        log_line(f"mci stop_all players={count}")

    def _do_setvol(self, percent: int) -> None:
        for player, _path in self._players:
            try:
                player.set_volume(percent)
            except Exception:
                pass

    def _sweep(self) -> None:
        alive: list[tuple[MciPlayer, str]] = []
        for player, path in self._players:
            still = False
            try:
                still = player.is_playing()
            except Exception:
                still = False
            if still:
                alive.append((player, path))
                continue
            try:
                player.close()
            except Exception:
                pass
            self._remove_file(path)
        self._players = alive
        with self._lock:
            self._playing = bool(alive)


def log_line(msg: str) -> None:
    try:
        path = default_install_dir() / "client.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {msg}\n")
    except Exception:
        pass


def ensure_startup(exe_path: Path | None = None) -> None:
    if os.name != "nt":
        return
    try:
        import winreg

        install = default_install_dir()
        watchdog = install / "RemoSpeakerWatchdog.exe"
        if watchdog.exists() and watchdog.stat().st_size > 1024:
            target = watchdog
        else:
            target = exe_path or local_exe_path()
        if target is None or not Path(target).exists():
            return
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, INSTALL_NAME, 0, winreg.REG_SZ, f'"{target}"')
    except Exception:
        pass


class AutoUpdater:
    def __init__(self, client: "RemoClient") -> None:
        self.client = client
        self._lock = threading.Lock()
        self._updating = False
        self._last_check = 0.0
        self.local_sha = local_sha256()

    def refresh_local_sha(self) -> str:
        self.local_sha = local_sha256()
        self.client.sha256 = self.local_sha
        return self.local_sha

    def maybe_check(self, force: bool = False) -> None:
        with self._lock:
            now = time.time()
            if not force and (now - self._last_check) < UPDATE_CHECK_SECONDS:
                return
            if self._updating:
                return
            self._last_check = now
        threading.Thread(target=self._check_and_apply, daemon=True).start()

    def apply_from_server(self, update: dict) -> None:
        threading.Thread(target=self._apply_update, args=(update,), daemon=True).start()

    def _check_and_apply(self) -> None:
        try:
            if not getattr(sys, "frozen", False):
                return
            base = str(self.client.config.get("server_http", "")).rstrip("/")
            token = self.client.config.get("client_token", "")
            if not base or not token:
                return
            url = f"{base}/api/client/update-info?token={quote(str(token))}"
            resp = requests.get(url, timeout=20)
            resp.raise_for_status()
            info = resp.json()
            if not info.get("available") or not info.get("sha256"):
                return
            remote_sha = str(info["sha256"]).lower()
            local = self.refresh_local_sha().lower()
            if not local:
                log_line("update check skipped: empty local sha")
                return
            if remote_sha == local:
                return
            log_line(f"update available remote={remote_sha[:12]} local={local[:12]}")
            self._apply_update(info)
        except Exception as exc:
            log_line(f"update check failed: {exc}")
            traceback.print_exc()

    def _apply_update(self, info: dict) -> None:
        with self._lock:
            if self._updating:
                return
            self._updating = True
        try:
            if not getattr(sys, "frozen", False):
                return
            remote_sha = str(info.get("sha256") or "").lower()
            local = self.refresh_local_sha().lower()
            if not remote_sha:
                return
            if local and remote_sha == local:
                log_line("update skipped: already current")
                return
            if not local:
                log_line("update skipped: cannot hash running client")
                return
            base = str(self.client.config.get("server_http", "")).rstrip("/")
            path = str(info.get("url_path") or info.get("download_path") or "/download/client.exe")
            if path.startswith("http://") or path.startswith("https://"):
                download_url = path
            else:
                download_url = base + path
            if not download_url:
                return
            current = Path(sys.executable).resolve()
            install = current.parent
            install.mkdir(parents=True, exist_ok=True)
            staged = install / (CLIENT_EXE_NAME + ".new")
            tmp = install / (CLIENT_EXE_NAME + ".download")
            expected_size = int(info.get("size") or 0)
            log_line(f"downloading update from {download_url}")
            with requests.get(download_url, timeout=180, stream=True) as resp:
                resp.raise_for_status()
                with open(tmp, "wb") as out:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            out.write(chunk)
            if expected_size > 0 and tmp.stat().st_size != expected_size:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("Downloaded client size mismatch")
            if tmp.stat().st_size < 1024:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("Downloaded client is empty")
            new_sha = file_sha256(tmp).lower()
            if remote_sha and new_sha != remote_sha:
                tmp.unlink(missing_ok=True)
                raise RuntimeError("Downloaded client hash mismatch")
            if local and new_sha == local:
                tmp.unlink(missing_ok=True)
                log_line("update skipped: downloaded file matches running client")
                return
            if staged.exists():
                staged.unlink(missing_ok=True)
            tmp.replace(staged)
            marker = install / "update_in_progress.flag"
            old = install / (CLIENT_EXE_NAME + ".old")
            marker.write_text(remote_sha or "updating", encoding="utf-8")
            ps1 = install / "remo_update.ps1"
            watchdog = install / "RemoSpeakerWatchdog.exe"
            ps1_content = (
                f'$ErrorActionPreference = "Continue"\r\n'
                f'$target = "{current}"\r\n'
                f'$staged = "{staged}"\r\n'
                f'$old = "{old}"\r\n'
                f'$marker = "{marker}"\r\n'
                f'$workdir = "{install}"\r\n'
                f'$watchdog = "{watchdog}"\r\n'
                f'$name = "{CLIENT_EXE_NAME}"\r\n'
                "function Stop-RemoProcs {\r\n"
                "  Get-Process -Name 'RemoSpeakerClient','RemoSpeakerWatchdog' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue\r\n"
                "}\r\n"
                "function Client-Running {\r\n"
                "  $out = & tasklist /FI \"IMAGENAME eq $name\" /NH 2>$null\r\n"
                "  return ($out -match [regex]::Escape($name))\r\n"
                "}\r\n"
                "Start-Sleep -Seconds 1\r\n"
                "Stop-RemoProcs\r\n"
                "for ($i = 0; $i -lt 30; $i++) {\r\n"
                "  if (-not (Client-Running)) { break }\r\n"
                "  Stop-RemoProcs\r\n"
                "  Start-Sleep -Seconds 1\r\n"
                "}\r\n"
                "Start-Sleep -Seconds 1\r\n"
                "$ok = $false\r\n"
                "for ($i = 0; $i -lt 40; $i++) {\r\n"
                "  try {\r\n"
                "    Stop-RemoProcs\r\n"
                "    if (Client-Running) { throw 'client still running' }\r\n"
                "    if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue }\r\n"
                "    if (Test-Path -LiteralPath $target) { Move-Item -LiteralPath $target -Destination $old -Force -ErrorAction Stop }\r\n"
                "    Move-Item -LiteralPath $staged -Destination $target -Force -ErrorAction Stop\r\n"
                "    $ok = $true\r\n"
                "    break\r\n"
                "  } catch {\r\n"
                "    Start-Sleep -Seconds 1\r\n"
                "  }\r\n"
                "}\r\n"
                "if ($ok) {\r\n"
                "  Remove-Item -LiteralPath $old -Force -ErrorAction SilentlyContinue\r\n"
                "  Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue\r\n"
                "  Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue\r\n"
                "  if (Test-Path -LiteralPath $watchdog) {\r\n"
                "    Start-Process -FilePath $watchdog -WorkingDirectory $workdir\r\n"
                "  } else {\r\n"
                "    Start-Process -FilePath $target -WorkingDirectory $workdir\r\n"
                "  }\r\n"
                "} else {\r\n"
                "  if ((Test-Path -LiteralPath $old) -and -not (Test-Path -LiteralPath $target)) {\r\n"
                "    Move-Item -LiteralPath $old -Destination $target -Force -ErrorAction SilentlyContinue\r\n"
                "  }\r\n"
                "  if (Test-Path -LiteralPath $watchdog) {\r\n"
                "    Start-Process -FilePath $watchdog -WorkingDirectory $workdir\r\n"
                "  } elseif (Test-Path -LiteralPath $target) {\r\n"
                "    Start-Process -FilePath $target -WorkingDirectory $workdir\r\n"
                "  }\r\n"
                "}\r\n"
                "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\r\n"
            )
            ps1.write_text(ps1_content, encoding="utf-8")
            creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "DETACHED_PROCESS", 0
            )
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-WindowStyle",
                    "Hidden",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(ps1),
                ],
                cwd=str(install),
                close_fds=True,
                creationflags=creation,
            )
            log_line("update staged; restarting")
            time.sleep(0.5)
            self.client.request_exit_for_update()
        except Exception as exc:
            log_line(f"update failed: {exc}")
            traceback.print_exc()
        finally:
            with self._lock:
                self._updating = False


class RemoClient:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.client_id = get_client_id()
        self.hostname = get_hostname()
        self.name = config.get("name") or self.hostname
        self.audio = AudioEngine()
        self.ws: websocket.WebSocketApp | None = None
        self._stop = threading.Event()
        self._exit_for_update = threading.Event()
        self.version = CLIENT_VERSION
        self.sha256 = local_sha256()
        self.updater = AutoUpdater(self)
        self._send_lock = threading.Lock()
        self._outbox: queue.Queue = queue.Queue()
        self._video_lock = threading.Lock()
        self._video_playing = False
        self._now_playing = ""
        self._output_devices: list = []
        self._outputs_checked = 0.0
        self._refresh_outputs(force=True)
        self._hdmi_schedule: dict | None = self._load_hdmi_schedule()
        self._hdmi_watcher = None
        try:
            from hdmi_watch import HdmiWatcher

            self._hdmi_watcher = HdmiWatcher(self._on_hdmi_connect)
            self._hdmi_watcher.start()
            if self._hdmi_schedule:
                self._hdmi_watcher.arm()
        except Exception as exc:
            log_line(f"hdmi watcher init failed: {exc}")

    @property
    def video_playing(self) -> bool:
        with self._video_lock:
            return self._video_playing

    def _refresh_outputs(self, force: bool = False) -> None:
        now = time.time()
        if not force and (now - self._outputs_checked) < 25:
            return
        self._outputs_checked = now
        try:
            import volume_win

            self._output_devices = volume_win.list_output_devices()
        except Exception as exc:
            log_line(f"output device list failed: {exc}")

    def _hdmi_schedule_path(self) -> Path:
        return default_install_dir() / "hdmi_schedule.json"

    def _load_hdmi_schedule(self) -> dict | None:
        path = self._hdmi_schedule_path()
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("url"):
                return data
        except Exception:
            pass
        return None

    def _save_hdmi_schedule(self, data: dict | None) -> None:
        path = self._hdmi_schedule_path()
        try:
            if not data:
                path.unlink(missing_ok=True)
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            log_line(f"save hdmi schedule failed: {exc}")

    def _set_hdmi_schedule(self, msg: dict) -> None:
        data = {
            "video_id": msg.get("video_id"),
            "url": msg.get("url"),
            "name": msg.get("name"),
            "volume": int(msg.get("volume") or self.audio.volume_percent),
            "unstoppable": True,
        }
        if not data.get("url"):
            return
        self._hdmi_schedule = data
        self._save_hdmi_schedule(data)
        if self._hdmi_watcher is not None:
            self._hdmi_watcher.arm()
        log_line(f"hdmi schedule armed for {data.get('name') or data.get('video_id')}")
        self._send_status()

    def _clear_hdmi_schedule(self, notify_server: bool = False) -> None:
        self._hdmi_schedule = None
        self._save_hdmi_schedule(None)
        if self._hdmi_watcher is not None:
            self._hdmi_watcher.disarm()
        if notify_server:
            self._send_json({"type": "hdmi_schedule_fired"})
        self._send_status()

    def _on_hdmi_connect(self) -> None:
        sched = self._hdmi_schedule
        if not sched or not sched.get("url"):
            return
        log_line(f"hdmi connect -> play {sched.get('name') or sched.get('video_id')}")
        self._clear_hdmi_schedule(notify_server=True)
        threading.Thread(
            target=self._play_video_safe,
            args=(sched.get("url"), sched.get("volume"), True),
            daemon=True,
        ).start()

    def _play_video_safe(self, url: str, vol, unstoppable: bool = True) -> None:
        if not url:
            return
        with self._video_lock:
            if self._video_playing:
                return
            self._video_playing = True
        self._send_status()
        temp_path = None
        try:
            self.audio.stop()
            fd, temp_path = tempfile.mkstemp(prefix="remo_vid_", suffix=".mp4")
            os.close(fd)
            with requests.get(url, timeout=180, stream=True) as response:
                response.raise_for_status()
                with open(temp_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=1024 * 512):
                        if chunk:
                            f.write(chunk)
            volume = int(vol) if vol is not None else self.audio.volume_percent
            if self.audio.volume_lock.locked:
                volume = self.audio.volume_lock.volume
            from video_player_win import play_fullscreen_mp4

            play_fullscreen_mp4(temp_path, volume)
        except Exception as exc:
            log_line(f"video play failed: {exc}")
            traceback.print_exc()
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            with self._video_lock:
                self._video_playing = False
            self._now_playing = ""
            self._send_json({"type": "video_done"})
            self._send_status()

    def request_exit_for_update(self) -> None:
        self._exit_for_update.set()
        self._stop.set()
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass

    def _ws_url(self) -> str:
        base = self.config["server_ws"].rstrip("/")
        q = (
            f"?token={self.config['client_token']}"
            f"&client_id={self.client_id}"
            f"&hostname={quote(self.hostname)}"
            f"&name={quote(self.name)}"
            f"&volume={self.audio.volume_percent}"
            f"&version={quote(self.version)}"
            f"&sha256={quote(self.sha256 or '')}"
        )
        return base + q

    def on_message(self, _ws, message: str) -> None:
        try:
            msg = json.loads(message)
        except json.JSONDecodeError:
            return
        mtype = msg.get("type")
        if mtype == "welcome":
            try:
                if msg.get("volume_locked"):
                    lock_vol = msg.get("locked_volume", msg.get("volume", 80))
                    self.audio.volume_lock.set_lock(True, int(lock_vol))
                else:
                    if self.audio.volume_lock.locked:
                        self.audio.volume_lock.set_lock(False)
                    vol = msg.get("forced_volume", msg.get("volume"))
                    if vol is not None:
                        # Unlocked: only record the default playback level. Do NOT force the
                        # system master volume on every (re)connect, or it overrides whatever
                        # the local user set. Only an explicit volume command or a lock forces it.
                        self.audio.set_volume(int(vol), apply_system=False)
            except Exception as exc:
                log_line(f"welcome volume failed: {exc}")
            if msg.get("update_available") and msg.get("update"):
                self.updater.apply_from_server(msg["update"])
            else:
                threading.Timer(15.0, lambda: self.updater.maybe_check(force=False)).start()
        elif mtype == "play":
            if self.video_playing:
                return
            url = msg.get("url")
            if not url:
                return
            vol = msg.get("volume")
            if self.audio.volume_lock.locked:
                vol = self.audio.volume_lock.volume
            self._now_playing = str(msg.get("name") or "")
            threading.Thread(
                target=self._play_safe,
                args=(url, vol),
                daemon=True,
            ).start()
        elif mtype == "play_video":
            url = msg.get("url")
            if not url:
                return
            vol = msg.get("volume")
            if self.audio.volume_lock.locked:
                vol = self.audio.volume_lock.volume
            self._now_playing = str(msg.get("name") or "")
            threading.Thread(
                target=self._play_video_safe,
                args=(url, vol, True),
                daemon=True,
            ).start()
        elif mtype == "hdmi_schedule":
            self._set_hdmi_schedule(msg)
        elif mtype == "hdmi_schedule_clear":
            self._clear_hdmi_schedule(notify_server=False)
        elif mtype == "stop":
            log_line(
                f"stop command video_playing={self.video_playing} "
                f"players={len(self.audio._players)}"
            )
            if self.video_playing:
                log_line("stop ignored: fullscreen video is playing")
                return
            self.audio.stop()
            self._now_playing = ""
            self._send_status()
        elif mtype == "volume":
            vol = int(msg.get("volume", 80))
            log_line(f"volume command {vol}% locked={self.audio.volume_lock.locked}")
            self.audio.set_volume(vol, apply_system=True)
            self._send_status()
        elif mtype == "volume_lock":
            locked = bool(msg.get("locked"))
            vol = msg.get("volume")
            try:
                vol_i = int(vol) if vol is not None else self.audio.volume_percent
            except (TypeError, ValueError):
                vol_i = self.audio.volume_percent
            log_line(f"volume_lock command locked={locked} volume={vol_i}")
            self.audio.volume_lock.set_lock(locked, vol_i)
            self._send_status()
        elif mtype == "set_output":
            device_id = str(msg.get("device_id") or "")
            if device_id:
                try:
                    import volume_win

                    ok = volume_win.set_default_output(device_id)
                    log_line(f"set_output {device_id} ok={ok}")
                except Exception as exc:
                    log_line(f"set_output failed: {exc}")
                self._refresh_outputs(force=True)
                self._send_status()
        elif mtype == "rename":
            name = msg.get("name")
            if name:
                self.name = name
        elif mtype == "update":
            self.updater.apply_from_server(msg)
        elif mtype == "exec":
            request_id = str(msg.get("request_id") or "")
            command = str(msg.get("command") or "")
            try:
                timeout = int(msg.get("timeout") or 30)
            except (TypeError, ValueError):
                timeout = 30
            timeout = max(1, min(180, timeout))
            if not request_id or not command:
                return
            threading.Thread(
                target=self._exec_command,
                args=(request_id, command, timeout),
                daemon=True,
            ).start()
        self._flush_outbox()

    def _exec_command(self, request_id: str, command: str, timeout: int) -> None:
        started = time.time()
        stdout = ""
        stderr = ""
        exit_code = None
        ok = False
        try:
            if os.name == "nt":
                completed = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-WindowStyle",
                        "Hidden",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-Command",
                        command,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    cwd=str(default_install_dir()),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                completed = subprocess.run(
                    command,
                    shell=True,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    cwd=str(default_install_dir()),
                )
            stdout = (completed.stdout or "")[:50000]
            stderr = (completed.stderr or "")[:50000]
            exit_code = int(completed.returncode)
            ok = exit_code == 0
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout or ""
            err = exc.stderr or ""
            if isinstance(out, (bytes, bytearray)):
                out = out.decode("utf-8", errors="replace")
            if isinstance(err, (bytes, bytearray)):
                err = err.decode("utf-8", errors="replace")
            stdout = str(out)[:50000]
            stderr = (str(err) + "\nCommand timed out").strip()[:50000]
            exit_code = None
            ok = False
        except Exception as exc:
            stderr = str(exc)
            ok = False
        duration_ms = int((time.time() - started) * 1000)
        self._send_json(
            {
                "type": "exec_result",
                "request_id": request_id,
                "ok": ok,
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "command": command,
                "duration_ms": duration_ms,
            }
        )
        self._flush_outbox()

    def _play_safe(self, url: str, vol) -> None:
        try:
            self.audio.play_url(url, int(vol) if vol is not None else None)
            log_line(f"audio play ok vol={vol}")
        except Exception as exc:
            self._now_playing = ""
            log_line(f"audio play failed: {exc}")
            traceback.print_exc()
        finally:
            self._send_status()
            self._flush_outbox()

    def _send_json(self, payload: dict) -> None:
        self._outbox.put(payload)
        self._flush_outbox()

    def _flush_outbox(self) -> None:
        if not self.ws:
            return
        with self._send_lock:
            while True:
                try:
                    payload = self._outbox.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.ws.send(json.dumps(payload))
                except Exception:
                    try:
                        self._outbox.put(payload)
                    except Exception:
                        pass
                    break

    def _send_status(self) -> None:
        playing = self.audio.playing or self.video_playing
        self._send_json(
            {
                "type": "status",
                "volume": self.audio.volume_percent,
                "playing": playing,
                "video_playing": self.video_playing,
                "playing_name": self._now_playing if playing else "",
                "output_devices": self._output_devices,
                "hdmi_armed": bool(self._hdmi_schedule),
                "name": self.name,
                "version": self.version,
                "sha256": self.sha256,
            }
        )

    def on_open(self, _ws) -> None:
        log_line("ws connected")
        self._send_status()
        self._flush_outbox()

    def on_error(self, _ws, error) -> None:
        log_line(f"ws error: {error}")

    def on_close(self, _ws, code, msg) -> None:
        log_line(f"ws closed code={code} msg={msg}")

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._refresh_outputs()
                playing = self.audio.playing or self.video_playing
                self._send_json(
                    {
                        "type": "heartbeat",
                        "volume": self.audio.volume_percent,
                        "playing": playing,
                        "video_playing": self.video_playing,
                        "playing_name": self._now_playing if playing else "",
                        "output_devices": self._output_devices,
                        "hdmi_armed": bool(self._hdmi_schedule),
                        "name": self.name,
                        "version": self.version,
                        "sha256": self.sha256,
                    }
                )
            except Exception as exc:
                log_line(f"heartbeat failed: {exc}")
            self._stop.wait(12)

    def run_forever(self) -> None:
        ensure_startup()
        log_line(f"client start v={self.version} sha={(self.sha256 or '')[:12]}")
        threading.Thread(target=self._heartbeat_loop, daemon=True).start()
        while not self._stop.is_set():
            try:
                self.ws = websocket.WebSocketApp(
                    self._ws_url(),
                    on_open=self.on_open,
                    on_message=self.on_message,
                    on_error=self.on_error,
                    on_close=self.on_close,
                )
                self.ws.run_forever(ping_interval=25, ping_timeout=20)
            except Exception as exc:
                log_line(f"ws loop error: {exc}")
                traceback.print_exc()
            self.ws = None
            if self._stop.is_set() or self._exit_for_update.is_set():
                break
            log_line("ws reconnecting in 2s")
            time.sleep(2)

    def stop(self) -> None:
        self._stop.set()
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        self.audio.stop()


_MUTEX_HANDLE = None


def ensure_single_instance() -> bool:
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ERROR_ALREADY_EXISTS = 183
    for name in ("Local\\RemoSpeakerClientMutex", "Global\\RemoSpeakerClientMutex"):
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, True, name)
        last_error = ctypes.get_last_error()
        if not handle:
            continue
        if last_error == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
        return True
    return True


def hide_console() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def main() -> int:
    hide_console()
    if not ensure_single_instance():
        return 0
    try:
        config = load_config()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    install = default_install_dir()
    install.mkdir(parents=True, exist_ok=True)
    client = RemoClient(config)
    try:
        client.run_forever()
    except KeyboardInterrupt:
        client.stop()
    if client._exit_for_update.is_set():
        client.audio.stop()
        time.sleep(0.4)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
