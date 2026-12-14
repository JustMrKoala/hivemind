import ctypes
import threading
from ctypes import POINTER, Structure, byref, c_byte, c_float, c_int, c_ulong, c_ushort, c_void_p, c_uint, c_wchar_p


_COM_LOCK = threading.Lock()
_TLS = threading.local()
_INTERFACE_CACHE = None
_INTERFACE_LOCK = threading.Lock()
_OUTPUT_IFACE_CACHE = None

CLSID_MMDEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
CLSID_POLICY_CONFIG = "{870af99c-171d-4f9e-af0d-e63df40c2bc9}"

_LOG = None


def set_logger(fn) -> None:
    global _LOG
    _LOG = fn


def _log(msg: str) -> None:
    try:
        if _LOG:
            _LOG(f"volume_win: {msg}")
    except Exception:
        pass


def _ensure_com() -> bool:
    if getattr(_TLS, "com_ready", False):
        return True
    ok = False
    try:
        from comtypes import CoInitialize

        CoInitialize()
        ok = True
    except Exception:
        try:
            import pythoncom

            pythoncom.CoInitialize()
            ok = True
        except Exception:
            try:
                hr = int(ctypes.windll.ole32.CoInitialize(None))
                ok = hr in (0, 1)
            except Exception:
                ok = False
    _TLS.com_ready = bool(ok)
    return bool(ok)


def set_master_volume_percent(percent: int) -> bool:
    percent = max(0, min(100, int(percent)))
    level = float(percent) / 100.0
    if _set_with_endpoint(level):
        return True
    clear_endpoint_cache()
    if _set_with_endpoint(level):
        return True
    if _set_with_pycaw(level):
        return True
    if _set_with_waveout(percent):
        verified = _get_with_endpoint()
        if verified is None:
            verified = _get_with_pycaw()
        if verified is not None and abs(float(verified) - level) < 0.02:
            return True
    return False


def get_master_volume_percent() -> int | None:
    level = _get_with_endpoint()
    if level is None:
        level = _get_with_pycaw()
    if level is None:
        return None
    return max(0, min(100, int(round(float(level) * 100.0))))


def _set_with_waveout(percent: int) -> bool:
    try:
        value = int(max(0, min(100, percent)) * 0xFFFF / 100)
        packed = (value & 0xFFFF) | ((value & 0xFFFF) << 16)
        err = ctypes.windll.winmm.waveOutSetVolume(0, ctypes.c_uint32(packed))
        return int(err) == 0
    except Exception:
        return False


def _get_with_waveout() -> float | None:
    try:
        packed = ctypes.c_uint32(0)
        err = ctypes.windll.winmm.waveOutGetVolume(0, byref(packed))
        if int(err) != 0:
            return None
        left = packed.value & 0xFFFF
        return float(left) / float(0xFFFF)
    except Exception:
        return None


def _set_with_pycaw(level: float) -> bool:
    try:
        if not _ensure_com():
            return False
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = ctypes.cast(interface, POINTER(IAudioEndpointVolume))
        volume.SetMasterVolumeLevelScalar(level, None)
        volume.SetMute(0, None)
        return True
    except Exception:
        return False


def _get_with_pycaw() -> float | None:
    try:
        if not _ensure_com():
            return None
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        volume = ctypes.cast(interface, POINTER(IAudioEndpointVolume))
        return float(volume.GetMasterVolumeLevelScalar())
    except Exception:
        return None


def _set_with_endpoint(level: float) -> bool:
    endpoint = _endpoint_volume()
    if endpoint is None:
        return False
    try:
        endpoint.SetMasterVolumeLevelScalar(float(level), None)
        endpoint.SetMute(0, None)
        return True
    except Exception:
        clear_endpoint_cache()
        return False


def _get_with_endpoint() -> float | None:
    endpoint = _endpoint_volume()
    if endpoint is None:
        return None
    try:
        return float(endpoint.GetMasterVolumeLevelScalar())
    except Exception:
        clear_endpoint_cache()
        return None


def _build_interfaces():
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class IAudioEndpointVolumeCallback(IUnknown):
        _iid_ = GUID("{657804FA-D6AD-4496-8A60-352752AF4F89}")
        _methods_ = [
            COMMETHOD([], HRESULT, "OnNotify", (["in"], c_void_p, "pNotify")),
        ]

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "RegisterControlChangeNotify",
                (["in"], POINTER(IAudioEndpointVolumeCallback), "pNotify"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "UnregisterControlChangeNotify",
                (["in"], POINTER(IAudioEndpointVolumeCallback), "pNotify"),
            ),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_ulong), "pnChannelCount")),
            COMMETHOD(
                [],
                HRESULT,
                "SetMasterVolumeLevel",
                (["in"], c_float, "fLevelDB"),
                (["in"], c_void_p, "pguidEventContext"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetMasterVolumeLevelScalar",
                (["in"], c_float, "fLevel"),
                (["in"], c_void_p, "pguidEventContext"),
            ),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD(
                [],
                HRESULT,
                "GetMasterVolumeLevelScalar",
                (["out"], POINTER(c_float), "pfLevel"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetChannelVolumeLevel",
                (["in"], c_ulong, "nChannel"),
                (["in"], c_float, "fLevelDB"),
                (["in"], c_void_p, "pguidEventContext"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetChannelVolumeLevelScalar",
                (["in"], c_ulong, "nChannel"),
                (["in"], c_float, "fLevel"),
                (["in"], c_void_p, "pguidEventContext"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetChannelVolumeLevel",
                (["in"], c_ulong, "nChannel"),
                (["out"], POINTER(c_float), "pfLevelDB"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetChannelVolumeLevelScalar",
                (["in"], c_ulong, "nChannel"),
                (["out"], POINTER(c_float), "pfLevel"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "SetMute",
                (["in"], c_int, "bMute"),
                (["in"], c_void_p, "pguidEventContext"),
            ),
            COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
            COMMETHOD(
                [],
                HRESULT,
                "GetVolumeStepInfo",
                (["out"], POINTER(c_ulong), "pnStep"),
                (["out"], POINTER(c_ulong), "pnStepCount"),
            ),
            COMMETHOD([], HRESULT, "VolumeStepUp", (["in"], c_void_p, "pguidEventContext")),
            COMMETHOD([], HRESULT, "VolumeStepDown", (["in"], c_void_p, "pguidEventContext")),
            COMMETHOD(
                [],
                HRESULT,
                "QueryHardwareSupport",
                (["out"], POINTER(c_ulong), "pdwHardwareSupportMask"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetVolumeRange",
                (["out"], POINTER(c_float), "pflVolumeMindB"),
                (["out"], POINTER(c_float), "pflVolumeMaxdB"),
                (["out"], POINTER(c_float), "pflVolumeIncrementdB"),
            ),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "Activate",
                (["in"], POINTER(GUID), "iid"),
                (["in"], c_ulong, "dwClsCtx"),
                (["in"], c_void_p, "pActivationParams"),
                (["out"], POINTER(c_void_p), "ppInterface"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "OpenPropertyStore",
                (["in"], c_ulong, "stgmAccess"),
                (["out"], POINTER(c_void_p), "ppProperties"),
            ),
            COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_void_p), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_ulong), "pdwState")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD(
                [],
                HRESULT,
                "EnumAudioEndpoints",
                (["in"], c_int, "dataFlow"),
                (["in"], c_ulong, "dwStateMask"),
                (["out"], POINTER(c_void_p), "ppDevices"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetDefaultAudioEndpoint",
                (["in"], c_int, "dataFlow"),
                (["in"], c_int, "role"),
                (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "GetDevice",
                (["in"], c_void_p, "pwstrId"),
                (["out"], POINTER(POINTER(IMMDevice)), "ppDevice"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "RegisterEndpointNotificationCallback",
                (["in"], c_void_p, "pClient"),
            ),
            COMMETHOD(
                [],
                HRESULT,
                "UnregisterEndpointNotificationCallback",
                (["in"], c_void_p, "pClient"),
            ),
        ]

    return IAudioEndpointVolume, IAudioEndpointVolumeCallback, IMMDevice, IMMDeviceEnumerator


def _interfaces():
    global _INTERFACE_CACHE
    with _INTERFACE_LOCK:
        if _INTERFACE_CACHE is None:
            _INTERFACE_CACHE = _build_interfaces()
        return _INTERFACE_CACHE


def _endpoint_volume(force_new: bool = False):
    if not force_new:
        cached = getattr(_TLS, "endpoint", None)
        if cached is not None:
            return cached
    try:
        if not _ensure_com():
            return None
        from comtypes import CLSCTX_ALL, CoCreateInstance, GUID, cast as com_cast

        IAudioEndpointVolume, _, IMMDevice, IMMDeviceEnumerator = _interfaces()
        CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        enumerator = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
        device = enumerator.GetDefaultAudioEndpoint(0, 1)
        iid = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        raw = device.Activate(byref(iid), CLSCTX_ALL, None)
        if not raw:
            return None
        try:
            endpoint = com_cast(raw, POINTER(IAudioEndpointVolume))
        except Exception:
            endpoint = ctypes.cast(raw, POINTER(IAudioEndpointVolume))
        if endpoint is None:
            return None
        _TLS.endpoint = endpoint
        return endpoint
    except Exception:
        _TLS.endpoint = None
        return None


def clear_endpoint_cache() -> None:
    _TLS.endpoint = None


class GUIDStruct(Structure):
    _fields_ = [
        ("Data1", c_ulong),
        ("Data2", c_ushort),
        ("Data3", c_ushort),
        ("Data4", c_byte * 8),
    ]


class AUDIO_VOLUME_NOTIFICATION_DATA(Structure):
    _fields_ = [
        ("guidEventContext", GUIDStruct),
        ("bMuted", c_int),
        ("fMasterVolume", c_float),
        ("nChannels", c_ulong),
        ("afChannelVolumes", c_float * 1),
    ]


class VolumeLockEnforcer:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._locked = False
        self._target = 80
        self._endpoint = None
        self._callback = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._kick = threading.Event()
        self._applying = False
        self._mode = "none"
        self._pending: int | None = None

    @property
    def locked(self) -> bool:
        with self._lock:
            return self._locked

    @property
    def target_percent(self) -> int:
        with self._lock:
            return int(self._target)

    def set_lock(self, locked: bool, volume: int | None = None) -> None:
        with self._lock:
            self._locked = bool(locked)
            if volume is not None:
                self._target = max(0, min(100, int(volume)))
            target = self._target
            is_locked = self._locked
        if is_locked:
            self._ensure_worker()
            self._request_apply(target)
        else:
            _log("set_lock OFF: stopping enforcer worker")
            self._stop_worker()
            _log(f"enforcer worker stopped (thread_alive={self._thread is not None})")

    def update_target(self, volume: int) -> None:
        with self._lock:
            self._target = max(0, min(100, int(volume)))
            target = self._target
            is_locked = self._locked
        if is_locked:
            self._request_apply(target)

    def _request_apply(self, percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        with self._lock:
            self._pending = percent
            worker_alive = self._thread is not None and self._thread.is_alive()
        if worker_alive:
            self._kick.set()
        self._do_apply(percent)

    def _do_apply(self, percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        _log(f"enforcer apply percent={percent} locked={self._locked}")
        with self._lock:
            self._applying = True
            endpoint = self._endpoint
            worker = self._thread
        try:
            on_worker = worker is not None and threading.current_thread() is worker
            if endpoint is not None and on_worker:
                try:
                    endpoint.SetMasterVolumeLevelScalar(float(percent) / 100.0, None)
                    endpoint.SetMute(0, None)
                    return
                except Exception:
                    pass
            if not set_master_volume_percent(percent):
                clear_endpoint_cache()
                set_master_volume_percent(percent)
        finally:
            with self._lock:
                self._applying = False

    def _ensure_worker(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._ready.clear()
        self._kick.clear()
        self._thread = threading.Thread(target=self._worker, name="RemoVolumeLock", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)

    def _stop_worker(self) -> None:
        self._stop.set()
        self._kick.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)
        self._thread = None
        self._endpoint = None
        self._callback = None
        self._mode = "none"
        self._pending = None
        self._kick.clear()

    def _drain_pending(self) -> int | None:
        with self._lock:
            if not self._locked:
                self._pending = None
                return None
            if self._pending is not None:
                target = int(self._pending)
                self._pending = None
                return target
            return int(self._target)

    def _worker(self) -> None:
        try:
            from comtypes import CoInitialize, CoUninitialize

            CoInitialize()
        except Exception:
            try:
                import pythoncom

                pythoncom.CoInitialize()
            except Exception:
                try:
                    ctypes.windll.ole32.CoInitialize(None)
                except Exception:
                    pass
        _TLS.com_ready = True
        clear_endpoint_cache()
        try:
            if self._start_callback_lock():
                self._mode = "callback"
                self._ready.set()
                _log("enforcer worker running mode=callback")
                target = self._drain_pending()
                if target is not None:
                    self._do_apply(target)
                while not self._stop.is_set():
                    self._kick.wait(1.0)
                    self._kick.clear()
                    if self._stop.is_set():
                        break
                    # Callback mode is event-driven: only correct when OnNotify (or an
                    # explicit target update) queued a pending value. Re-applying on every
                    # idle timeout snaps the volume back constantly and races with unlock.
                    with self._lock:
                        pending = self._pending
                        self._pending = None
                        locked = self._locked
                    if pending is not None and locked:
                        self._do_apply(pending)
                self._stop_callback_lock()
            else:
                self._mode = "poll"
                self._ready.set()
                _log("enforcer worker running mode=poll (callback unavailable)")
                target = self._drain_pending()
                if target is not None:
                    self._do_apply(target)
                self._poll_loop()
        finally:
            clear_endpoint_cache()
            try:
                from comtypes import CoUninitialize

                CoUninitialize()
            except Exception:
                try:
                    import pythoncom

                    pythoncom.CoUninitialize()
                except Exception:
                    try:
                        ctypes.windll.ole32.CoUninitialize()
                    except Exception:
                        pass
            _TLS.com_ready = False

    def _start_callback_lock(self) -> bool:
        try:
            from comtypes import CLSCTX_ALL, COMObject, CoCreateInstance, GUID, cast as com_cast

            IAudioEndpointVolume, IAudioEndpointVolumeCallback, IMMDevice, IMMDeviceEnumerator = (
                _interfaces()
            )
            owner = self

            class Callback(COMObject):
                _com_interfaces_ = [IAudioEndpointVolumeCallback]

                def OnNotify(self, pNotify):
                    try:
                        if not pNotify:
                            return 0
                        data = ctypes.cast(pNotify, POINTER(AUDIO_VOLUME_NOTIFICATION_DATA)).contents
                        with owner._lock:
                            if not owner._locked or owner._applying:
                                return 0
                            target = owner._target / 100.0
                            muted = bool(data.bMuted)
                            current = float(data.fMasterVolume)
                        if muted or abs(current - target) >= 0.005:
                            _log(
                                f"OnNotify reassert target={int(round(target*100))} "
                                f"current={int(round(current*100))} locked={owner._locked}"
                            )
                            owner._request_apply(int(round(target * 100)))
                    except Exception:
                        pass
                    return 0

            CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
            enumerator = CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, CLSCTX_ALL)
            device = enumerator.GetDefaultAudioEndpoint(0, 1)
            iid = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
            raw = device.Activate(byref(iid), CLSCTX_ALL, None)
            if not raw:
                return False
            try:
                endpoint = com_cast(raw, POINTER(IAudioEndpointVolume))
            except Exception:
                endpoint = ctypes.cast(raw, POINTER(IAudioEndpointVolume))
            callback = Callback()
            endpoint.RegisterControlChangeNotify(callback)
            self._endpoint = endpoint
            self._callback = callback
            _TLS.endpoint = endpoint
            _log("callback lock registered")
            return True
        except Exception as exc:
            _log(f"callback lock register failed: {exc}")
            self._endpoint = None
            self._callback = None
            return False

    def _stop_callback_lock(self) -> None:
        try:
            if self._endpoint is not None and self._callback is not None:
                self._endpoint.UnregisterControlChangeNotify(self._callback)
        except Exception:
            pass
        self._endpoint = None
        self._callback = None

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            self._kick.wait(0.75)
            self._kick.clear()
            if self._stop.is_set():
                break
            target = self._drain_pending()
            if target is None:
                with self._lock:
                    if not self._locked:
                        continue
                    target = int(self._target)
            try:
                current = get_master_volume_percent()
                if current is None or abs(current - target) >= 1:
                    self._do_apply(target)
            except Exception:
                try:
                    self._do_apply(target)
                except Exception:
                    pass


_GLOBAL_ENFORCER: VolumeLockEnforcer | None = None
_GLOBAL_ENFORCER_LOCK = threading.Lock()


def get_enforcer() -> VolumeLockEnforcer:
    global _GLOBAL_ENFORCER
    with _GLOBAL_ENFORCER_LOCK:
        if _GLOBAL_ENFORCER is None:
            _GLOBAL_ENFORCER = VolumeLockEnforcer()
        return _GLOBAL_ENFORCER


# ---------------------------------------------------------------------------
# Audio output device selection (choose which render endpoint is the default)
# ---------------------------------------------------------------------------

def _build_output_interfaces():
    from comtypes import COMMETHOD, GUID, HRESULT, IUnknown

    class IMMDeviceX(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate",
                      (["in"], POINTER(GUID), "iid"), (["in"], c_ulong, "ctx"),
                      (["in"], c_void_p, "p"), (["out"], POINTER(c_void_p), "i")),
            COMMETHOD([], HRESULT, "OpenPropertyStore",
                      (["in"], c_ulong, "a"), (["out"], POINTER(c_void_p), "p")),
            COMMETHOD([], HRESULT, "GetId", (["out"], POINTER(c_void_p), "ppstrId")),
            COMMETHOD([], HRESULT, "GetState", (["out"], POINTER(c_ulong), "s")),
        ]

    class IMMDeviceCollectionX(IUnknown):
        _iid_ = GUID("{0BD7A1BE-7A1A-44DB-8397-CC5392387B5E}")
        _methods_ = [
            COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(c_uint), "n")),
            COMMETHOD([], HRESULT, "Item",
                      (["in"], c_uint, "i"), (["out"], POINTER(POINTER(IMMDeviceX)), "d")),
        ]

    class IMMDeviceEnumeratorX(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints",
                      (["in"], c_int, "flow"), (["in"], c_uint, "mask"),
                      (["out"], POINTER(POINTER(IMMDeviceCollectionX)), "c")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint",
                      (["in"], c_int, "flow"), (["in"], c_int, "role"),
                      (["out"], POINTER(POINTER(IMMDeviceX)), "d")),
        ]

    def _ph(name):
        return COMMETHOD([], HRESULT, name, (["in"], c_void_p, "a"), (["in"], c_void_p, "b"))

    class IPolicyConfig(IUnknown):
        _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
        _methods_ = [
            _ph("GetMixFormat"), _ph("GetDeviceFormat"), _ph("ResetDeviceFormat"),
            _ph("SetDeviceFormat"), _ph("GetProcessingPeriod"), _ph("SetProcessingPeriod"),
            _ph("GetShareMode"), _ph("SetShareMode"), _ph("GetPropertyValue"),
            _ph("SetPropertyValue"),
            COMMETHOD([], HRESULT, "SetDefaultEndpoint",
                      (["in"], c_wchar_p, "wszDeviceId"), (["in"], c_int, "eRole")),
            COMMETHOD([], HRESULT, "SetEndpointVisibility",
                      (["in"], c_wchar_p, "d"), (["in"], c_int, "v")),
        ]

    return IMMDeviceX, IMMDeviceCollectionX, IMMDeviceEnumeratorX, IPolicyConfig


def _output_interfaces():
    global _OUTPUT_IFACE_CACHE
    with _INTERFACE_LOCK:
        if _OUTPUT_IFACE_CACHE is None:
            _OUTPUT_IFACE_CACHE = _build_output_interfaces()
        return _OUTPUT_IFACE_CACHE


def _read_pwstr(ptr) -> str:
    if not ptr:
        return ""
    try:
        value = ctypes.wstring_at(ptr)
    finally:
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoTaskMemFree.argtypes = [c_void_p]
            ole32.CoTaskMemFree.restype = None
            ole32.CoTaskMemFree(ptr)
        except Exception:
            pass
    return value


def _device_name_from_id(device_id: str) -> str:
    try:
        import winreg

        guid = "{" + device_id.rsplit("}.{", 1)[1]
        base = (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
            "\\" + guid + r"\Properties"
        )
        endpoint = desc = None
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as key:
            try:
                endpoint, _ = winreg.QueryValueEx(key, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")
            except OSError:
                pass
            try:
                desc, _ = winreg.QueryValueEx(key, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")
            except OSError:
                pass
        if endpoint and desc:
            return f"{endpoint} ({desc})"
        return endpoint or desc or device_id
    except Exception:
        return device_id


def list_output_devices() -> list:
    """Active render endpoints as [{"id", "name", "default"}]."""
    out: list = []
    try:
        if not _ensure_com():
            return out
        from comtypes import CLSCTX_ALL, CoCreateInstance, GUID

        _dev, _coll, IMMDeviceEnumeratorX, _pc = _output_interfaces()
        enum = CoCreateInstance(GUID(CLSID_MMDEVICE_ENUMERATOR), IMMDeviceEnumeratorX, CLSCTX_ALL)
        default_id = ""
        try:
            default_id = _read_pwstr(enum.GetDefaultAudioEndpoint(0, 0).GetId())
        except Exception:
            default_id = ""
        coll = enum.EnumAudioEndpoints(0, 0x1)  # eRender, DEVICE_STATE_ACTIVE
        count = int(coll.GetCount())
        for i in range(count):
            try:
                dev = coll.Item(i)
                dev_id = _read_pwstr(dev.GetId())
                if not dev_id:
                    continue
                out.append({
                    "id": dev_id,
                    "name": _device_name_from_id(dev_id),
                    "default": dev_id == default_id,
                })
            except Exception:
                continue
        out.sort(key=lambda d: d["name"].lower())
    except Exception as exc:
        _log(f"list_output_devices failed: {exc}")
    return out


def get_default_output_id() -> str:
    try:
        if not _ensure_com():
            return ""
        from comtypes import CLSCTX_ALL, CoCreateInstance, GUID

        _dev, _coll, IMMDeviceEnumeratorX, _pc = _output_interfaces()
        enum = CoCreateInstance(GUID(CLSID_MMDEVICE_ENUMERATOR), IMMDeviceEnumeratorX, CLSCTX_ALL)
        return _read_pwstr(enum.GetDefaultAudioEndpoint(0, 0).GetId())
    except Exception:
        return ""


def set_default_output(device_id: str) -> bool:
    if not device_id:
        return False
    try:
        if not _ensure_com():
            return False
        from comtypes import CLSCTX_ALL, CoCreateInstance, GUID

        _dev, _coll, _enum, IPolicyConfig = _output_interfaces()
        pc = CoCreateInstance(GUID(CLSID_POLICY_CONFIG), IPolicyConfig, CLSCTX_ALL)
        for role in (0, 1, 2):  # eConsole, eMultimedia, eCommunications
            pc.SetDefaultEndpoint(device_id, role)
        clear_endpoint_cache()
        _log(f"default output set to {device_id}")
        return True
    except Exception as exc:
        _log(f"set_default_output failed: {exc}")
        return False
