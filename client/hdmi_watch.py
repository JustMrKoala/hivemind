import ctypes
import threading
import time
from collections.abc import Callable


def _display_signature() -> str:
    user32 = ctypes.windll.user32
    parts: list[str] = []
    try:
        count = int(user32.GetSystemMetrics(80))
        parts.append(f"monitors={count}")
    except Exception:
        parts.append("monitors=?")

    class DISPLAY_DEVICEW(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("DeviceName", ctypes.c_wchar * 32),
            ("DeviceString", ctypes.c_wchar * 128),
            ("StateFlags", ctypes.c_uint32),
            ("DeviceID", ctypes.c_wchar * 128),
            ("DeviceKey", ctypes.c_wchar * 128),
        ]

    DISPLAY_DEVICE_ACTIVE = 0x1
    DISPLAY_DEVICE_ATTACHED_TO_DESKTOP = 0x1
    i = 0
    while True:
        dev = DISPLAY_DEVICEW()
        dev.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dev), 0):
            break
        flags = int(dev.StateFlags)
        if flags & (DISPLAY_DEVICE_ACTIVE | DISPLAY_DEVICE_ATTACHED_TO_DESKTOP):
            parts.append(f"{dev.DeviceName}:{dev.DeviceString}:{flags}")
        i += 1
        if i > 32:
            break
    return "|".join(parts)


class HdmiWatcher:
    def __init__(self, on_connect: Callable[[], None], poll_seconds: float = 1.5) -> None:
        self._on_connect = on_connect
        self._poll = max(0.5, float(poll_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last = ""
        self._armed = False

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        try:
            self._last = _display_signature()
        except Exception:
            self._last = ""
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def arm(self) -> None:
        self._armed = True
        try:
            self._last = _display_signature()
        except Exception:
            pass

    def disarm(self) -> None:
        self._armed = False

    @property
    def armed(self) -> bool:
        return self._armed

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                sig = _display_signature()
                if self._armed and self._last:
                    prev_count = self._parse_count(self._last)
                    new_count = self._parse_count(sig)
                    if new_count > prev_count:
                        self._armed = False
                        self._last = sig
                        try:
                            self._on_connect()
                        except Exception:
                            pass
                        continue
                    if new_count == prev_count and sig != self._last and new_count > 0:
                        prev_parts = set(self._last.split("|"))
                        new_parts = set(sig.split("|"))
                        if len(new_parts - prev_parts) > 0:
                            self._armed = False
                            self._last = sig
                            try:
                                self._on_connect()
                            except Exception:
                                pass
                            continue
                self._last = sig
            except Exception:
                pass
            self._stop.wait(self._poll)

    @staticmethod
    def _parse_count(sig: str) -> int:
        try:
            for part in sig.split("|"):
                if part.startswith("monitors="):
                    return int(part.split("=", 1)[1])
        except Exception:
            pass
        return 0
