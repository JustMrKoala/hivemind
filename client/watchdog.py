import os
import subprocess
import sys
import time
from pathlib import Path

INSTALL_NAME = "RemoSpeaker"
CLIENT_EXE_NAME = "RemoSpeakerClient.exe"
WATCHDOG_EXE_NAME = "RemoSpeakerWatchdog.exe"
RUN_VALUE_NAME = "RemoSpeaker"
UPDATE_MARKER_NAME = "update_in_progress.flag"
STAGED_NAME = CLIENT_EXE_NAME + ".new"
POLL_SECONDS = 3.0
MIN_BACKOFF = 1.0
MAX_BACKOFF = 30.0


def install_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(local) / INSTALL_NAME


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def client_path() -> Path:
    candidates = [
        app_dir() / CLIENT_EXE_NAME,
        install_dir() / CLIENT_EXE_NAME,
    ]
    for path in candidates:
        if path.exists() and path.stat().st_size > 1024:
            return path
    return install_dir() / CLIENT_EXE_NAME


def log_line(msg: str) -> None:
    try:
        path = install_dir() / "watchdog.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{stamp} {msg}\n")
    except Exception:
        pass


def update_in_progress() -> bool:
    root = install_dir()
    marker = root / UPDATE_MARKER_NAME
    staged = root / STAGED_NAME
    script = root / "remo_update.ps1"
    if marker.exists() or staged.exists() or script.exists():
        return True
    return False


def try_finish_update() -> bool:
    root = install_dir()
    staged = root / STAGED_NAME
    target = root / CLIENT_EXE_NAME
    marker = root / UPDATE_MARKER_NAME
    old = root / (CLIENT_EXE_NAME + ".old")
    if not staged.exists() or staged.stat().st_size < 1024:
        return False
    if client_running():
        return False
    try:
        if old.exists():
            old.unlink(missing_ok=True)
        if target.exists():
            try:
                target.replace(old)
            except Exception:
                try:
                    os.replace(str(target), str(old))
                except Exception as exc:
                    log_line(f"update rename old failed: {exc}")
                    return False
        try:
            staged.replace(target)
        except Exception:
            os.replace(str(staged), str(target))
        for extra in (old, marker, root / "remo_update.ps1", root / (CLIENT_EXE_NAME + ".download")):
            try:
                extra.unlink(missing_ok=True)
            except Exception:
                pass
        log_line("update applied by watchdog")
        return True
    except Exception as exc:
        log_line(f"update apply failed: {exc}")
        return False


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


_MUTEX_HANDLE = None


def ensure_single_instance() -> bool:
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ERROR_ALREADY_EXISTS = 183
    for name in ("Local\\RemoSpeakerWatchdogMutex", "Global\\RemoSpeakerWatchdogMutex"):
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


def ensure_startup() -> None:
    if os.name != "nt":
        return
    try:
        import winreg

        if getattr(sys, "frozen", False):
            target = Path(sys.executable).resolve()
        else:
            target = install_dir() / WATCHDOG_EXE_NAME
            if not target.exists():
                target = client_path()
        if not target.exists():
            return
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, f'"{target}"')
    except Exception as exc:
        log_line(f"startup register failed: {exc}")


def client_running() -> bool:
    if os.name != "nt":
        return False
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {CLIENT_EXE_NAME}", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=10,
        )
        out = (completed.stdout or "").lower()
        return CLIENT_EXE_NAME.lower() in out
    except Exception:
        return False


def start_client() -> bool:
    path = client_path()
    if not path.exists():
        log_line(f"client missing: {path}")
        return False
    try:
        creation = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        ) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            [str(path)],
            cwd=str(path.parent),
            close_fds=True,
            creationflags=creation,
        )
        log_line(f"started client: {path}")
        return True
    except Exception as exc:
        log_line(f"start failed: {exc}")
        return False


def main() -> int:
    hide_console()
    if not ensure_single_instance():
        return 0
    install_dir().mkdir(parents=True, exist_ok=True)
    ensure_startup()
    log_line("watchdog started")
    backoff = MIN_BACKOFF
    while True:
        try:
            if update_in_progress():
                if not client_running():
                    if try_finish_update():
                        if start_client():
                            backoff = MIN_BACKOFF
                            time.sleep(2.0)
                            continue
                    log_line("update in progress; waiting to swap client")
                else:
                    log_line("update in progress; waiting for client exit")
                time.sleep(1.0)
                continue
            if client_running():
                backoff = MIN_BACKOFF
            else:
                log_line("client not running; restarting")
                if start_client():
                    time.sleep(2.0)
                    if client_running():
                        backoff = MIN_BACKOFF
                    else:
                        time.sleep(backoff)
                        backoff = min(MAX_BACKOFF, backoff * 1.5)
                else:
                    time.sleep(backoff)
                    backoff = min(MAX_BACKOFF, backoff * 1.5)
        except Exception as exc:
            log_line(f"loop error: {exc}")
            time.sleep(backoff)
            backoff = min(MAX_BACKOFF, backoff * 1.5)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
