import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import winreg
import zipfile
from io import BytesIO
from pathlib import Path

INSTALL_NAME = "RemoSpeaker"
CLIENT_EXE_NAME = "RemoSpeakerClient.exe"
WATCHDOG_EXE_NAME = "RemoSpeakerWatchdog.exe"
SETUP_EXE_NAME = "RemoSpeakerSetup.exe"
STANDALONE_EXE_NAME = "RemoSpeakerStandalone.exe"
CONFIG_NAME = "config.json"
RUN_VALUE_NAME = "RemoSpeaker"
PKG_START = b"RS_PKG_START_V1"
PKG_END = b"RS_PKG_END_V1"
PROCESS_NAMES = (
    "RemoSpeakerClient.exe",
    "RemoSpeakerWatchdog.exe",
    "RemoSpeakerSetup.exe",
    "RemoSpeakerStandalone.exe",
)


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def install_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(local) / INSTALL_NAME


def extract_embedded_package(dest: Path) -> dict | None:
    if not getattr(sys, "frozen", False):
        return None
    exe_path = Path(sys.executable).resolve()
    try:
        data = exe_path.read_bytes()
    except Exception:
        return None
    start = data.rfind(PKG_START)
    end = data.rfind(PKG_END)
    if start < 0 or end < 0 or end <= start:
        return None
    payload = data[start + len(PKG_START) : end]
    if not payload:
        return None
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BytesIO(payload), "r") as zf:
        zf.extractall(dest)
    config_path = dest / CONFIG_NAME
    if not config_path.exists():
        return None
    return json.loads(config_path.read_text(encoding="utf-8"))


def load_config(extract_dir: Path | None = None) -> tuple[dict, Path | None]:
    if extract_dir is None:
        extract_dir = Path(tempfile.mkdtemp(prefix="remo_setup_"))
    embedded = extract_embedded_package(extract_dir)
    if embedded is not None:
        return embedded, extract_dir
    candidates = [
        app_dir() / CONFIG_NAME,
        Path.cwd() / CONFIG_NAME,
        install_dir() / CONFIG_NAME,
        extract_dir / CONFIG_NAME,
    ]
    for path in candidates:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8")), None
    raise FileNotFoundError(
        "No server config found in this installer.\n\n"
        "Download the standalone EXE from the RemoSpeaker web panel."
    )


def download_file(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "RemoSpeakerSetup/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
        shutil.copyfileobj(resp, out)


def add_to_startup(exe_path: Path) -> None:
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, f'"{exe_path}"')


def remove_startup_entries() -> None:
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    names = (RUN_VALUE_NAME, "RemoSpeakerClient", "RemoSpeakerSetup", "RemoSpeakerStandalone")
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_ALL_ACCESS) as key:
            for name in names:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
                except OSError:
                    pass
    except OSError:
        pass


def kill_old_processes() -> None:
    self_name = Path(sys.executable).name.lower() if getattr(sys, "frozen", False) else ""
    killed = False
    for name in PROCESS_NAMES:
        if self_name and name.lower() == self_name:
            continue
        proc = subprocess.run(
            ["taskkill", "/F", "/IM", name, "/T"],
            capture_output=True,
            text=True,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            killed = True
    # Only wait for handles to release when we actually terminated something;
    # a fresh install has nothing running and should not pause at all.
    if killed:
        time.sleep(0.4)


def safe_rmtree(path: Path) -> None:
    if not path.exists():
        return
    for _ in range(4):
        try:
            shutil.rmtree(path, ignore_errors=False)
            if not path.exists():
                return
        except Exception:
            time.sleep(0.4)
    shutil.rmtree(path, ignore_errors=True)


def purge_old_installs(keep_dir: Path | None = None) -> tuple[list[str], str | None]:
    notes: list[str] = []
    preserved_id: str | None = None
    kill_old_processes()
    remove_startup_entries()
    keep_resolved: Path | None = None
    if keep_dir is not None:
        try:
            keep_resolved = keep_dir.resolve()
        except Exception:
            keep_resolved = keep_dir

    candidates: list[Path] = []
    local = Path(os.environ.get("LOCALAPPDATA") or str(Path.home()))
    roaming = Path(os.environ.get("APPDATA") or str(Path.home()))
    prog = Path(os.environ.get("ProgramFiles") or r"C:\Program Files")
    prog86 = Path(os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)")
    for base in (local, roaming, prog, prog86, Path.home()):
        candidates.append(base / INSTALL_NAME)
        candidates.append(base / "RemoSpeakerClient")
        candidates.append(base / "RemoSpeakerSetup")

    for path in app_dir().glob("RemoSpeaker*.exe"):
        if getattr(sys, "frozen", False) and path.resolve() == Path(sys.executable).resolve():
            continue
        try:
            path.unlink(missing_ok=True)
            notes.append(f"Removed {path}")
        except Exception:
            pass

    for folder in candidates:
        if not folder.exists():
            continue
        mid = folder / "machine_id.txt"
        if preserved_id is None and mid.exists():
            try:
                value = mid.read_text(encoding="utf-8").strip()
                if value:
                    preserved_id = value
            except Exception:
                pass
        safe_rmtree(folder)
        notes.append(f"Removed old install: {folder}")

    temp_root = Path(tempfile.gettempdir())
    for path in temp_root.glob("remo_setup_*"):
        try:
            if keep_resolved is not None and path.resolve() == keep_resolved:
                continue
        except Exception:
            pass
        safe_rmtree(path)
    for path in temp_root.glob("remo_*.mp3"):
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass

    if preserved_id:
        notes.append("Preserved machine id for reinstall")
    return notes, preserved_id


def message(title: str, text: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
    except Exception:
        print(f"{title}: {text}")


def error(title: str, text: str) -> None:
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:
        print(f"{title}: {text}", file=sys.stderr)


def is_admin() -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def main() -> int:
    extract_dir = Path(tempfile.mkdtemp(prefix="remo_setup_"))
    try:
        config, _ = load_config(extract_dir)
    except Exception as exc:
        error("Setup", str(exc))
        return 1

    try:
        cleanup_notes, preserved_id = purge_old_installs(extract_dir)

        target = install_dir()
        target.mkdir(parents=True, exist_ok=True)
        if preserved_id:
            (target / "machine_id.txt").write_text(preserved_id, encoding="utf-8")

        config_dest = target / CONFIG_NAME
        config_dest.write_text(json.dumps(config, indent=2), encoding="utf-8")

        client_dest = target / CLIENT_EXE_NAME
        local_client = extract_dir / CLIENT_EXE_NAME
        if not local_client.exists():
            local_client = app_dir() / CLIENT_EXE_NAME
        if local_client.exists():
            shutil.copy2(local_client, client_dest)
        else:
            base = str(config.get("server_http", "")).rstrip("/")
            if not base:
                raise RuntimeError("server_http missing from config")
            url = f"{base}/download/client.exe"
            _fd, _tmp = tempfile.mkstemp(suffix=".exe")
            os.close(_fd)
            tmp = Path(_tmp)
            try:
                download_file(url, tmp)
                shutil.move(str(tmp), str(client_dest))
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except Exception:
                        pass
        if not client_dest.exists() or client_dest.stat().st_size < 1024:
            raise RuntimeError(
                "Client files missing from this installer. "
                "Rebuild the standalone from the RemoSpeaker admin panel."
            )

        watchdog_dest = target / WATCHDOG_EXE_NAME
        local_watchdog = extract_dir / WATCHDOG_EXE_NAME
        if not local_watchdog.exists():
            local_watchdog = app_dir() / WATCHDOG_EXE_NAME
        if local_watchdog.exists():
            shutil.copy2(local_watchdog, watchdog_dest)
        else:
            base = str(config.get("server_http", "")).rstrip("/")
            if base:
                try:
                    url = f"{base}/download/watchdog.exe"
                    _fd, _tmp = tempfile.mkstemp(suffix=".exe")
                    os.close(_fd)
                    tmp = Path(_tmp)
                    try:
                        download_file(url, tmp)
                        shutil.move(str(tmp), str(watchdog_dest))
                    finally:
                        if tmp.exists():
                            try:
                                tmp.unlink()
                            except Exception:
                                pass
                except Exception:
                    pass

        launch_exe = watchdog_dest if watchdog_dest.exists() and watchdog_dest.stat().st_size > 1024 else client_dest
        add_to_startup(launch_exe)

        subprocess.Popen(
            [str(launch_exe)],
            cwd=str(target),
            close_fds=True,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        admin_note = "Administrator rights: yes" if is_admin() else "Administrator rights: no"
        message("Setup", f"Clean install complete\n\n{admin_note}")
        return 0
    except Exception as exc:
        traceback.print_exc()
        error("Setup", str(exc))
        return 1
    finally:
        try:
            shutil.rmtree(extract_dir, ignore_errors=True)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
