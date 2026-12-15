"""Host-native working-folder picker for the local operator runtime.

The browser File System Access API cannot supply a real host path to the API
process for agents/terminals. This module opens an OS folder dialog on the
machine running the API (loopback operator only).
"""

from __future__ import annotations

import ctypes
import concurrent.futures
import atexit
import json
import logging
import math
import os
import queue
import platform
import subprocess
import threading
import time
import uuid
if platform.system() == "Windows":
    from ctypes import wintypes
else:  # ctypes.wintypes raises ValueError on non-Windows interpreters.
    class _PortableWinTypes:
        """Windows ABI aliases so this module imports off Windows.

        The structures below are only ever handed to real Win32 APIs on a
        Windows host. Defining them with portable ctypes aliases elsewhere
        keeps the route modules (and therefore the API process) importable on
        Linux and macOS, where the picker reports itself unavailable instead.
        """

        BOOL = ctypes.c_long
        DWORD = ctypes.c_ulong
        HWND = ctypes.c_void_p
        LPCWSTR = ctypes.c_wchar_p
        UINT = ctypes.c_uint
        ULONG = ctypes.c_ulong

    wintypes = _PortableWinTypes()
from functools import lru_cache
from pathlib import Path


class FolderPickCancelled(Exception):
    """User closed the OS folder dialog without choosing a path."""


class FolderPickUnavailable(Exception):
    """No host folder picker is available in this environment."""


class _WindowsPickerLifecycle:
    """Serialize request cancellation with the irreversible Show() commit."""

    _PREPARING = "preparing"
    _SHOWING = "showing"
    _CANCELLED = "cancelled"
    _FINISHED = "finished"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = self._PREPARING

    def try_begin_show(
        self,
        *,
        deadline: float,
        cancellation_event: threading.Event,
    ) -> bool:
        """Atomically commit to Show(), unless the request already revoked it."""
        with self._lock:
            if (
                self._state != self._PREPARING
                or cancellation_event.is_set()
                or time.monotonic() >= deadline
            ):
                if self._state == self._PREPARING:
                    self._state = self._CANCELLED
                return False
            self._state = self._SHOWING
            return True

    def cancel_before_show(self) -> bool:
        """Revoke an uncommitted Show(); return True if Show was committed."""
        with self._lock:
            if self._state == self._PREPARING:
                self._state = self._CANCELLED
                return False
            return self._state == self._SHOWING

    def finish(self) -> None:
        with self._lock:
            self._state = self._FINISHED


_WINDOWS_PICKER_SINGLE_FLIGHT = threading.Lock()

_PICKER_LOGGER = logging.getLogger("pdo.host_folder_picker")
_PICKER_THREAD_STATE = threading.local()
_PICKER_SESSION: "_WindowsPickerSession | None" = None
_PICKER_SESSION_LOCK = threading.Lock()


def _default_session_initialize() -> None:
    ole32, _shell32, _user32 = _windows_libraries()
    _check_hresult(
        int(
            ole32.CoInitializeEx(
                None,
                _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE,
            )
        ),
        "Windows COM initialization",
    )


def _default_session_create_dialog() -> ctypes.c_void_p:
    ole32, _shell32, _user32 = _windows_libraries()
    dialog = ctypes.c_void_p()
    _check_hresult(
        int(
            ole32.CoCreateInstance(
                ctypes.byref(_CLSID_FILE_OPEN_DIALOG),
                None,
                _CLSCTX_INPROC_SERVER,
                ctypes.byref(_IID_FILE_DIALOG),
                ctypes.byref(dialog),
            )
        ),
        "Windows folder dialog activation",
    )
    _check_hresult(
        _call_com(
            dialog,
            _IFileDialog_SET_CLIENT_GUID,
            ctypes.byref(_PDO_FOLDER_DIALOG_CLIENT_GUID),
            argument_types=(ctypes.POINTER(_Guid),),
        ),
        "assigning Windows folder dialog state",
    )
    return dialog


def _default_session_release(dialog: ctypes.c_void_p | None) -> None:
    ole32, _shell32, _user32 = _windows_libraries()
    if dialog is not None and dialog.value:
        _release_com(dialog)
    ole32.CoUninitialize()


class _WindowsPickerSession:
    """One long-lived STA thread that owns COM and a reusable IFileDialog.

    The OS dialog is expensive to stand up (thread, apartment, COM activation,
    shell namespace). Keeping those alive across picks removes that cost from
    the click path while the per-request guards (single flight, deadline,
    cancellation, presentation) stay exactly as they were.
    """

    def __init__(
        self,
        *,
        initialize=None,
        create_dialog=None,
        release=None,
    ) -> None:
        self._requests: "queue.Queue[tuple[object, concurrent.futures.Future[object]] | None]" = queue.Queue()
        self._start_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ready_error: BaseException | None = None
        self._initialize = initialize or _default_session_initialize
        self._create_dialog = create_dialog or _default_session_create_dialog
        self._release = release or _default_session_release

    @property
    def alive(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def ensure_started(self, timeout: float = 15.0) -> None:
        with self._start_lock:
            if self.alive:
                return
            self._ready.clear()
            self._ready_error = None
            thread = threading.Thread(
                target=self._serve,
                name="pdo-windows-folder-picker-sta",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        if not self._ready.wait(timeout):
            raise FolderPickUnavailable("could not start Windows folder picker")
        if self._ready_error is not None:
            raise FolderPickUnavailable("could not start Windows folder picker") from self._ready_error

    def _serve(self) -> None:
        dialog: ctypes.c_void_p | None = None
        try:
            self._initialize()
            dialog = self._create_dialog()
            _PICKER_THREAD_STATE.dialog = dialog
            self._ready.set()
        except BaseException as exc:  # noqa: BLE001 - reported to the requester
            self._ready_error = exc
            self._ready.set()
            return
        try:
            while True:
                item = self._requests.get()
                if item is None:
                    break
                action, future = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(action())
                except BaseException as exc:  # noqa: BLE001 - surfaced on the request thread
                    future.set_exception(exc)
        finally:
            _PICKER_THREAD_STATE.dialog = None
            try:
                self._release(dialog)
            except Exception:  # noqa: BLE001 - shutdown must not raise
                _PICKER_LOGGER.exception("folder.picker.session_release_failed")
            self._thread = None

    def submit(self, action) -> concurrent.futures.Future:
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._requests.put((action, future))
        return future

    def close_open_dialog(self) -> bool:
        """Close a dialog a previous request left behind; best effort."""
        if not self.alive:
            return False
        future = self.submit(_close_dialog_on_session_thread)
        try:
            return bool(future.result(timeout=2.0))
        except Exception:  # noqa: BLE001 - shutdown is best effort
            return False

    def shutdown(self) -> None:
        if not self.alive:
            return
        self._requests.put(None)
        thread = self._thread
        if thread is not None:
            thread.join(timeout=5.0)


def _close_dialog_on_session_thread() -> bool:
    dialog = getattr(_PICKER_THREAD_STATE, "dialog", None)
    if dialog is None or not dialog.value:
        return False
    try:
        _call_com(
            dialog,
            _IFileDialog_CLOSE,
            _HRESULT(_HRESULT_CANCELLED),
            argument_types=(_HRESULT,),
        )
    except Exception:  # noqa: BLE001 - closing an already-closed dialog is fine
        return False
    return True


def _windows_picker_session() -> _WindowsPickerSession:
    global _PICKER_SESSION
    with _PICKER_SESSION_LOCK:
        if _PICKER_SESSION is None:
            _PICKER_SESSION = _WindowsPickerSession()
        return _PICKER_SESSION


def prewarm_host_folder_picker() -> bool:
    """Stand up the STA thread and COM dialog ahead of the first click."""
    if platform.system() != "Windows":
        return False
    if os.environ.get("PDO_FOLDER_PICKER_PREWARM", "").strip() in {"0", "false", "no"}:
        return False
    try:
        _windows_picker_session().ensure_started()
    except Exception:  # noqa: BLE001 - prewarm never fails a request
        _PICKER_LOGGER.warning("folder.picker.prewarm_failed", exc_info=True)
        return False
    return True


def shutdown_host_folder_picker() -> None:
    session = _PICKER_SESSION
    if session is not None:
        session.shutdown()


atexit.register(shutdown_host_folder_picker)


def pick_host_folder(
    *,
    title: str = "Select a working folder",
    initial_directory: str | Path | None = None,
) -> str:
    """Open a native OS folder dialog and return the absolute path.

    Test hooks:
    - PDO_FOLDER_PICKER_PATH: return this path without a dialog.
    - PDO_FOLDER_PICKER_CANCEL=1: simulate cancel.
    - PDO_FOLDER_PICKER_DISABLE=1: raise FolderPickUnavailable.
    """
    if os.environ.get("PDO_FOLDER_PICKER_DISABLE", "").strip() in {"1", "true", "yes"}:
        raise FolderPickUnavailable("host folder picker is disabled")
    if os.environ.get("PDO_FOLDER_PICKER_CANCEL", "").strip() in {"1", "true", "yes"}:
        raise FolderPickCancelled("folder selection cancelled")

    forced = str(os.environ.get("PDO_FOLDER_PICKER_PATH") or "").strip()
    if forced:
        return str(Path(forced).expanduser())

    initial_path = ""
    if initial_directory is not None:
        # Never resolve or stat here: a dead mapped drive or UNC path can block
        # the request for seconds. The dialog itself treats a bad path as
        # "no initial folder" and falls back to the saved last-folder state.
        raw_initial = os.path.expanduser(str(initial_directory)).strip()
        if raw_initial:
            initial_path = (
                os.path.abspath(raw_initial)
                if not os.path.isabs(raw_initial)
                else raw_initial
            )

    system = platform.system()
    if system == "Windows":
        return _pick_windows(title, initial_path)
    if system == "Darwin":
        return _pick_macos(title, initial_path)
    return _pick_linux(title, initial_path)


def _pick_windows(title: str, initial_directory: str = "") -> str:
    # A native modal naturally occupies one API worker while the operator uses
    # it. Fail closed on concurrent requests so a wedged OS dialog cannot
    # multiply into thread-pool exhaustion or several overlapping pickers.
    if not _WINDOWS_PICKER_SINGLE_FLIGHT.acquire(blocking=False):
        raise FolderPickUnavailable("another Windows folder picker is already active")
    try:
        return _pick_windows_single_flight(title, initial_directory)
    finally:
        _WINDOWS_PICKER_SINGLE_FLIGHT.release()


def _pick_windows_single_flight(title: str, initial_directory: str = "") -> str:
    # The dialog lives on one long-lived STA thread (see _WindowsPickerSession);
    # this function keeps every per-request guard: single flight, the deadline,
    # cancellation before an irreversible Show(), and bounded post-timeout waits.
    started_at = time.monotonic()
    phase_times: dict[str, float] = {"_started_at": started_at}

    def mark(phase: str) -> None:
        phase_times[phase] = round((time.monotonic() - started_at) * 1000.0, 2)

    selected_paths: list[str] = []
    completion_times: list[float] = []
    cancellation_event = threading.Event()
    lifecycle = _WindowsPickerLifecycle()
    deadline_expired = False

    session = _windows_picker_session()
    session_was_warm = session.alive
    try:
        session.ensure_started()
    except FolderPickUnavailable:
        raise
    except Exception as exc:
        raise FolderPickUnavailable("could not start Windows folder picker") from exc
    mark("session_ready")
    # Arm the request deadline only once the session is ready: warm startup is
    # prewarmed, and a cold start must not silently consume the dialog budget.
    deadline = time.monotonic() + _WINDOWS_PICKER_TIMEOUT_SECONDS

    def run_picker() -> None:
        _PICKER_THREAD_STATE.timing = phase_times
        try:
            selected_paths.append(
                _pick_windows_sta(
                    title,
                    initial_directory,
                    0,
                    deadline=deadline,
                    cancellation_event=cancellation_event,
                    lifecycle=lifecycle,
                )
            )
        finally:
            _PICKER_THREAD_STATE.timing = None
            lifecycle.finish()
            completion_times.append(time.monotonic())

    try:
        future = session.submit(run_picker)
    except Exception as exc:  # A dead session queue must not surface as a hang.
        raise FolderPickUnavailable("could not start Windows folder picker") from exc
    mark("submitted")

    try:
        try:
            future.result(timeout=max(0.0, deadline - time.monotonic()))
        except concurrent.futures.TimeoutError:
            deadline_expired = True
            cancellation_event.set()
            show_was_committed = lifecycle.cancel_before_show()
            if show_was_committed:
                # Once the worker atomically committed to Show(), returning
                # could let a dialog appear after the request is gone. The
                # owning-STA timer closes it; wait for that acknowledgement.
                try:
                    future.result()
                except Exception:  # noqa: BLE001 - mapped below
                    pass
            else:
                # Launch permission is revoked. The worker can finish cleanup
                # later but can never enter Show(); keep the request wait bounded.
                try:
                    future.result(timeout=_WINDOWS_PICKER_CLOSE_GRACE_SECONDS)
                except concurrent.futures.TimeoutError:
                    raise FolderPickUnavailable(
                        "Windows folder picker did not close after its "
                        f"{_WINDOWS_PICKER_TIMEOUT_SECONDS:g}-second timeout"
                    ) from None
                except Exception:  # noqa: BLE001 - mapped below
                    pass
        except Exception:  # noqa: BLE001 - mapped below via future.exception()
            pass

        if completion_times and completion_times[0] > deadline:
            deadline_expired = True

        failure = future.exception()
        if failure is not None:
            if deadline_expired and not isinstance(
                failure, (FolderPickCancelled, FolderPickUnavailable)
            ):
                raise FolderPickUnavailable(
                    f"Windows folder picker timed out after {_WINDOWS_PICKER_TIMEOUT_SECONDS:g} seconds"
                ) from failure
            if isinstance(failure, (FolderPickCancelled, FolderPickUnavailable)):
                raise failure
            raise FolderPickUnavailable("could not open Windows folder picker") from failure
        if deadline_expired:
            raise FolderPickUnavailable(
                f"Windows folder picker timed out after {_WINDOWS_PICKER_TIMEOUT_SECONDS:g} seconds"
            )
        if not selected_paths or not selected_paths[0].strip():
            raise FolderPickUnavailable("Windows folder picker returned no path")
        return selected_paths[0].strip()
    finally:
        mark("finished")
        phase_times.pop("_started_at", None)
        _PICKER_LOGGER.info(
            "folder.picker.timing %s",
            json.dumps(
                {
                    "warm_session": session_was_warm,
                    "phases_ms": phase_times,
                    "timeout_s": _WINDOWS_PICKER_TIMEOUT_SECONDS,
                },
                sort_keys=True,
            ),
        )


class _Guid(ctypes.Structure):
    _fields_ = [
        # Fixed-width fields keep this module importable on non-Windows hosts,
        # where ctypes.wintypes aliases can follow the host C ABI.
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, value: str) -> _Guid:
        return cls.from_buffer_copy(uuid.UUID(value).bytes_le)


class _Rect(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_int32),
        ("top", ctypes.c_int32),
        ("right", ctypes.c_int32),
        ("bottom", ctypes.c_int32),
    ]


class _Point(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int32),
        ("y", ctypes.c_int32),
    ]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD),
        ("monitor", _Rect),
        ("work", _Rect),
        ("flags", wintypes.DWORD),
    ]


class _FlashInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.UINT),
        ("window", wintypes.HWND),
        ("flags", wintypes.DWORD),
        ("count", wintypes.UINT),
        ("timeout", wintypes.DWORD),
    ]


_HRESULT = ctypes.c_int32
_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_TIMERPROC = _WINFUNCTYPE(
    None,
    wintypes.HWND,
    wintypes.UINT,
    ctypes.c_size_t,
    wintypes.DWORD,
)

_CLSID_FILE_OPEN_DIALOG = _Guid.parse("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
_IID_FILE_DIALOG = _Guid.parse("42F85136-DB7E-439C-85F1-E4075D135FC8")
_IID_SHELL_ITEM = _Guid.parse("43826D1E-E718-42EE-BC55-A1E261C37BFE")
_IID_IOLE_WINDOW = _Guid.parse("00000114-0000-0000-C000-000000000046")
_PDO_FOLDER_DIALOG_CLIENT_GUID = _Guid.parse("A9CFEC20-7A89-4DF4-8F52-9EB74D0E1A33")

_CLSCTX_INPROC_SERVER = 0x00000001
_COINIT_APARTMENTTHREADED = 0x00000002
_COINIT_DISABLE_OLE1DDE = 0x00000004

_FOS_NO_CHANGE_DIRECTORY = 0x00000008
_FOS_PICK_FOLDERS = 0x00000020
_FOS_FORCE_FILE_SYSTEM = 0x00000040
_FOS_PATH_MUST_EXIST = 0x00000800
_SIGDN_FILE_SYSTEM_PATH = 0x80058000
_HRESULT_CANCELLED = 0x800704C7
_WINDOWS_PICKER_TIMEOUT_SECONDS = 600.0
_WINDOWS_PICKER_CLOSE_GRACE_SECONDS = 5.0
_WINDOWS_PICKER_PRESENTATION_INTERVAL_MS = 25
_WINDOWS_PICKER_PRESENTATION_MAX_ATTEMPTS = 40
_WINDOWS_PICKER_PRESENTATION_CLOSE_MAX_ATTEMPTS = 6
_WINDOWS_PICKER_PRESENTATION_CLOSE_DEADLINE_SECONDS = 2.0
_WINDOWS_PICKER_PRESENTATION_CLOSE_MAX_BACKOFF_TICKS = 16
_WINDOWS_PICKER_MIN_WIDTH = 960
_WINDOWS_PICKER_MIN_HEIGHT = 640

_MONITOR_DEFAULT_TO_NEAREST = 0x00000002
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_WM_CLOSE = 0x0010
_FLASHW_ALL = 0x00000003
_HWND_TOP = ctypes.c_void_p(0)
_HWND_TOPMOST = ctypes.c_void_p(-1)
_HWND_NOT_TOPMOST = ctypes.c_void_p(-2)

# IUnknown occupies slots 0-2. These are the inherited IFileDialog and
# IShellItem slots from shobjidl_core.h.
_IUnknown_QUERY_INTERFACE = 0
_IUnknown_RELEASE = 2
_IOleWindow_GET_WINDOW = 3
_IFileDialog_SHOW = 3
_IFileDialog_SET_OPTIONS = 9
_IFileDialog_GET_OPTIONS = 10
_IFileDialog_SET_DEFAULT_FOLDER = 11
_IFileDialog_SET_FOLDER = 12
_IFileDialog_SET_TITLE = 17
_IFileDialog_SET_OK_BUTTON_LABEL = 18
_IFileDialog_GET_RESULT = 20
_IFileDialog_CLOSE = 23
_IFileDialog_SET_CLIENT_GUID = 24
_IShellItem_GET_DISPLAY_NAME = 5


@lru_cache(maxsize=1)
def _windows_libraries():
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = _HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_Guid),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Guid),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = _HRESULT
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None

    shell32.SHCreateItemFromParsingName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(_Guid),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHCreateItemFromParsingName.restype = _HRESULT

    user32.SetTimer.argtypes = [
        wintypes.HWND,
        ctypes.c_size_t,
        wintypes.UINT,
        _TIMERPROC,
    ]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(_Point)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.MonitorFromPoint.argtypes = [_Point, wintypes.DWORD]
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.FlashWindowEx.argtypes = [ctypes.POINTER(_FlashInfo)]
    user32.FlashWindowEx.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_Rect)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MonitorInfo)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        user32.GetDpiForWindow.restype = wintypes.UINT

    return ole32, shell32, user32


def _unsigned_hresult(result: int) -> int:
    return result & 0xFFFFFFFF


def _hresult_failed(result: int) -> bool:
    return bool(_unsigned_hresult(result) & 0x80000000)


def _check_hresult(result: int, operation: str) -> None:
    if _hresult_failed(result):
        raise FolderPickUnavailable(
            f"{operation} failed (HRESULT 0x{_unsigned_hresult(result):08X})"
        )


def _com_method(interface, slot: int, result_type, *argument_types):
    if not interface or not interface.value:
        raise FolderPickUnavailable("Windows folder picker returned a null COM interface")
    vtable = ctypes.cast(
        interface,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
    ).contents
    method_address = vtable[slot]
    if not method_address:
        raise FolderPickUnavailable("Windows folder picker returned an invalid COM interface")
    return _WINFUNCTYPE(result_type, ctypes.c_void_p, *argument_types)(method_address)


def _call_com(interface, slot: int, *arguments, argument_types=()) -> int:
    method = _com_method(interface, slot, _HRESULT, *argument_types)
    return int(method(interface, *arguments))


def _release_com(interface: ctypes.c_void_p) -> None:
    if interface and interface.value:
        release = _com_method(interface, _IUnknown_RELEASE, wintypes.ULONG)
        release(interface)
        interface.value = None


def _cursor_monitor(user32) -> int:
    """Capture the monitor where the operator most likely initiated Browse."""
    point = _Point()
    if not user32.GetCursorPos(ctypes.byref(point)):
        return 0
    return int(user32.MonitorFromPoint(point, _MONITOR_DEFAULT_TO_NEAREST) or 0)


def _windows_dialog_thread_id(
    user32,
    dialog_window: int,
    *,
    expected_thread_id: int = 0,
) -> int:
    """Validate that an exact IOleWindow handle still belongs to this process."""
    process_identifier = wintypes.DWORD()
    thread_identifier = int(
        user32.GetWindowThreadProcessId(
            wintypes.HWND(dialog_window),
            ctypes.byref(process_identifier),
        )
    )
    if (
        not thread_identifier
        or int(process_identifier.value) != os.getpid()
        or (expected_thread_id and thread_identifier != expected_thread_id)
    ):
        raise FolderPickUnavailable("Windows folder dialog window identity changed")
    return thread_identifier


def _dialog_geometry(
    rect: _Rect,
    work: _Rect,
    *,
    scale: float,
    force_center: bool,
) -> tuple[int, int, int, int]:
    work_width = max(1, work.right - work.left)
    work_height = max(1, work.bottom - work.top)
    margin = max(16, math.ceil(32 * scale))
    max_width = max(1, work_width - (2 * margin))
    max_height = max(1, work_height - (2 * margin))
    minimum_width = min(math.ceil(_WINDOWS_PICKER_MIN_WIDTH * scale), max_width)
    minimum_height = min(math.ceil(_WINDOWS_PICKER_MIN_HEIGHT * scale), max_height)

    current_width = max(0, rect.right - rect.left)
    current_height = max(0, rect.bottom - rect.top)
    width = min(max(current_width, minimum_width), max_width)
    height = min(max(current_height, minimum_height), max_height)
    current_is_usable = (
        not force_center
        and current_width >= minimum_width
        and current_height >= minimum_height
        and rect.left >= work.left
        and rect.top >= work.top
        and rect.right <= work.right
        and rect.bottom <= work.bottom
    )
    if current_is_usable:
        return rect.left, rect.top, width, height
    return (
        work.left + max(0, (work_width - width) // 2),
        work.top + max(0, (work_height - height) // 2),
        width,
        height,
    )


def _present_windows_dialog(
    user32,
    dialog_window: int,
    target_monitor: int,
) -> None:
    """Make the ownerless picker visible and enforce usable minimum geometry."""
    window = wintypes.HWND(dialog_window)
    rect = _Rect()
    if not user32.GetWindowRect(window, ctypes.byref(rect)):
        raise OSError(ctypes.get_last_error(), "could not read Windows folder dialog bounds")

    current_monitor = user32.MonitorFromWindow(window, _MONITOR_DEFAULT_TO_NEAREST)
    monitor = target_monitor or current_monitor
    if not monitor:
        raise OSError(ctypes.get_last_error(), "could not find Windows folder dialog monitor")
    monitor_info = _MonitorInfo()
    monitor_info.size = ctypes.sizeof(_MonitorInfo)
    if not user32.GetMonitorInfoW(monitor, ctypes.byref(monitor_info)):
        raise OSError(ctypes.get_last_error(), "could not read Windows monitor work area")

    # If Windows initially put this ownerless dialog on another display, first
    # move it to the cursor monitor without activating it. GetDpiForWindow then
    # reflects the destination monitor before final DPI-aware sizing.
    force_center = bool(current_monitor and int(current_monitor) != int(monitor))
    if force_center:
        provisional = _dialog_geometry(rect, monitor_info.work, scale=1.0, force_center=True)
        if not user32.SetWindowPos(
            window,
            _HWND_TOP,
            *provisional,
            _SWP_NOACTIVATE,
        ):
            raise OSError(
                ctypes.get_last_error(),
                "could not move Windows folder dialog to the operator monitor",
            )

    dpi_function = getattr(user32, "GetDpiForWindow", None)
    dpi = int(dpi_function(window)) if dpi_function is not None else 96
    if dpi <= 0:
        dpi = 96
    scale = dpi / 96
    x, y, width, height = _dialog_geometry(
        rect,
        monitor_info.work,
        scale=scale,
        force_center=force_center,
    )

    if not user32.SetWindowPos(
        window,
        _HWND_TOPMOST,
        x,
        y,
        width,
        height,
        _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
    ):
        raise OSError(ctypes.get_last_error(), "could not present Windows folder dialog")

    foreground_granted = bool(user32.SetForegroundWindow(window))
    # HWND_NOTOPMOST places the dialog at the head of the normal window group.
    # Demote synchronously in this same responsive STA callback so a later shell
    # stall can never strand an ownerless dialog above every application.
    _demote_windows_dialog(user32, dialog_window)
    if not foreground_granted:
        flash = _FlashInfo()
        flash.size = ctypes.sizeof(_FlashInfo)
        flash.window = window
        flash.flags = _FLASHW_ALL
        flash.count = 3
        flash.timeout = 0
        user32.FlashWindowEx(ctypes.byref(flash))


def _demote_windows_dialog(user32, dialog_window: int) -> None:
    if not user32.SetWindowPos(
        wintypes.HWND(dialog_window),
        _HWND_NOT_TOPMOST,
        0,
        0,
        0,
        0,
        _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE,
    ):
        raise OSError(
            ctypes.get_last_error(),
            "could not restore Windows folder dialog to normal Z-order",
        )


def _pick_windows_sta(
    title: str,
    initial_directory: str,
    owner_window: int,
    *,
    deadline: float | None = None,
    cancellation_event: threading.Event | None = None,
    lifecycle: _WindowsPickerLifecycle | None = None,
) -> str:
    if platform.system() != "Windows":
        raise FolderPickUnavailable("Windows folder picker is unavailable on this host")
    if deadline is None:
        deadline = time.monotonic() + _WINDOWS_PICKER_TIMEOUT_SECONDS
    if cancellation_event is None:
        cancellation_event = threading.Event()
    if lifecycle is None:
        lifecycle = _WindowsPickerLifecycle()
    if cancellation_event.is_set() or time.monotonic() >= deadline:
        raise FolderPickUnavailable("Windows folder picker timed out before opening")

    ole32, shell32, user32 = _windows_libraries()
    target_monitor = _cursor_monitor(user32)
    # A warm session thread already owns COM and a reusable dialog; a direct
    # call (tests, non-session callers) still creates and tears down its own.
    reusable_dialog = getattr(_PICKER_THREAD_STATE, "dialog", None)
    owns_apartment = reusable_dialog is None
    if owns_apartment:
        initialize_result = int(
            ole32.CoInitializeEx(
                None,
                _COINIT_APARTMENTTHREADED | _COINIT_DISABLE_OLE1DDE,
            )
        )
        _check_hresult(initialize_result, "Windows COM initialization")

    dialog = reusable_dialog if reusable_dialog is not None else ctypes.c_void_p()
    dialog_window_interface = ctypes.c_void_p()
    initial_item = ctypes.c_void_p()
    selected_item = ctypes.c_void_p()
    path_pointer = ctypes.c_void_p()
    timeout_timer_identifier = 0
    presentation_timer_identifier = 0
    timeout_triggered = False
    timeout_failures: list[Exception] = []
    presentation_attempts = 0
    presentation_completed = False
    presentation_state = "discover"
    presentation_window = 0
    presentation_window_thread_id = 0
    presentation_failures: list[Exception] = []
    presentation_close_failures: list[Exception] = []
    presentation_close_attempts = 0
    presentation_close_retry_ticks = 0
    presentation_close_deadline = 0.0

    @_TIMERPROC
    def close_after_timeout(_window, _message, event_identifier, _tick_count) -> None:
        nonlocal timeout_triggered
        timeout_triggered = True
        cancellation_event.set()
        if event_identifier:
            user32.KillTimer(None, event_identifier)
        try:
            close_result = _call_com(
                dialog,
                _IFileDialog_CLOSE,
                _HRESULT(_HRESULT_CANCELLED),
                argument_types=(_HRESULT,),
            )
            _check_hresult(close_result, "closing timed-out Windows folder dialog")
        except Exception as exc:
            # Never allow an exception to escape a native TimerProc callback.
            timeout_failures.append(exc)

    @_TIMERPROC
    def present_after_show(_window, _message, event_identifier, _tick_count) -> None:
        nonlocal presentation_attempts, presentation_completed
        nonlocal presentation_close_attempts, presentation_close_deadline
        nonlocal presentation_close_retry_ticks, presentation_state
        nonlocal presentation_window, presentation_window_thread_id
        if presentation_completed:
            return

        try:
            if presentation_state == "discover":
                presentation_attempts += 1
                dialog_window = wintypes.HWND()
                get_window_result = _call_com(
                    dialog_window_interface,
                    _IOleWindow_GET_WINDOW,
                    ctypes.byref(dialog_window),
                    argument_types=(ctypes.POINTER(wintypes.HWND),),
                )
                if _hresult_failed(get_window_result) or not dialog_window.value:
                    if presentation_attempts < _WINDOWS_PICKER_PRESENTATION_MAX_ATTEMPTS:
                        return
                    if _hresult_failed(get_window_result):
                        _check_hresult(
                            get_window_result,
                            "reading Windows folder dialog window",
                        )
                    raise FolderPickUnavailable(
                        "Windows folder dialog window never became available"
                    )
                presentation_window = int(dialog_window.value)
                presentation_window_thread_id = _windows_dialog_thread_id(
                    user32,
                    presentation_window,
                )
                _present_windows_dialog(
                    user32,
                    presentation_window,
                    target_monitor,
                )
                presentation_completed = True
                timing = getattr(_PICKER_THREAD_STATE, "timing", None)
                if isinstance(timing, dict) and "_started_at" in timing:
                    timing["visible"] = round(
                        (time.monotonic() - timing["_started_at"]) * 1000.0,
                        2,
                    )
                if event_identifier:
                    user32.KillTimer(None, event_identifier)
                return
        except Exception as exc:
            if not presentation_failures:
                presentation_failures.append(exc)
            presentation_state = "closing"
            if not presentation_close_deadline:
                presentation_close_deadline = (
                    time.monotonic() + _WINDOWS_PICKER_PRESENTATION_CLOSE_DEADLINE_SECONDS
                )

        if presentation_state == "closing":
            if (
                presentation_close_retry_ticks > 0
                and time.monotonic() < presentation_close_deadline
            ):
                presentation_close_retry_ticks -= 1
                return
            try:
                _check_hresult(
                    _call_com(
                        dialog,
                        _IFileDialog_CLOSE,
                        _HRESULT(_HRESULT_CANCELLED),
                        argument_types=(_HRESULT,),
                    ),
                    "closing unpresentable Windows folder dialog",
                )
                presentation_close_failures.clear()
                presentation_completed = True
                if event_identifier:
                    user32.KillTimer(None, event_identifier)
            except Exception as close_exc:
                presentation_close_attempts += 1
                presentation_close_failures[:] = [close_exc]
                close_deadline_reached = (
                    presentation_close_attempts >= _WINDOWS_PICKER_PRESENTATION_CLOSE_MAX_ATTEMPTS
                    or time.monotonic() >= presentation_close_deadline
                )
                if close_deadline_reached:
                    posted_close = False
                    try:
                        if presentation_window:
                            _windows_dialog_thread_id(
                                user32,
                                presentation_window,
                                expected_thread_id=presentation_window_thread_id,
                            )
                            posted_close = bool(
                                user32.PostMessageW(
                                    wintypes.HWND(presentation_window),
                                    _WM_CLOSE,
                                    0,
                                    0,
                                )
                            )
                    except Exception as post_exc:
                        presentation_close_failures[:] = [post_exc]
                    if not posted_close and presentation_close_failures:
                        cancellation_event.set()
                    # A successfully posted WM_CLOSE is processed by Show's
                    # modal loop. If even that fails, stop the hot retry loop;
                    # the request and single-flight latch remain fail-closed.
                    presentation_completed = True
                    if event_identifier:
                        user32.KillTimer(None, event_identifier)
                    return
                presentation_close_retry_ticks = min(
                    1 << (presentation_close_attempts - 1),
                    _WINDOWS_PICKER_PRESENTATION_CLOSE_MAX_BACKOFF_TICKS,
                )

    try:
        if owns_apartment:
            create_result = int(
                ole32.CoCreateInstance(
                    ctypes.byref(_CLSID_FILE_OPEN_DIALOG),
                    None,
                    _CLSCTX_INPROC_SERVER,
                    ctypes.byref(_IID_FILE_DIALOG),
                    ctypes.byref(dialog),
                )
            )
            _check_hresult(create_result, "Windows folder dialog activation")
            _check_hresult(
                _call_com(
                    dialog,
                    _IFileDialog_SET_CLIENT_GUID,
                    ctypes.byref(_PDO_FOLDER_DIALOG_CLIENT_GUID),
                    argument_types=(ctypes.POINTER(_Guid),),
                ),
                "assigning Windows folder dialog state",
            )
        _check_hresult(
            _call_com(
                dialog,
                _IUnknown_QUERY_INTERFACE,
                ctypes.byref(_IID_IOLE_WINDOW),
                ctypes.byref(dialog_window_interface),
                argument_types=(
                    ctypes.POINTER(_Guid),
                    ctypes.POINTER(ctypes.c_void_p),
                ),
            ),
            "accessing Windows folder dialog window",
        )

        options = wintypes.DWORD()
        _check_hresult(
            _call_com(
                dialog,
                _IFileDialog_GET_OPTIONS,
                ctypes.byref(options),
                argument_types=(ctypes.POINTER(wintypes.DWORD),),
            ),
            "reading Windows folder dialog options",
        )
        options.value |= (
            _FOS_NO_CHANGE_DIRECTORY
            | _FOS_PICK_FOLDERS
            | _FOS_FORCE_FILE_SYSTEM
            | _FOS_PATH_MUST_EXIST
        )
        _check_hresult(
            _call_com(
                dialog,
                _IFileDialog_SET_OPTIONS,
                options,
                argument_types=(wintypes.DWORD,),
            ),
            "configuring Windows folder dialog options",
        )
        _check_hresult(
            _call_com(
                dialog,
                _IFileDialog_SET_TITLE,
                title,
                argument_types=(wintypes.LPCWSTR,),
            ),
            "setting Windows folder dialog title",
        )
        _check_hresult(
            _call_com(
                dialog,
                _IFileDialog_SET_OK_BUTTON_LABEL,
                "Select Folder",
                argument_types=(wintypes.LPCWSTR,),
            ),
            "setting Windows folder dialog button label",
        )

        folder_path = initial_directory
        folder_slot = _IFileDialog_SET_FOLDER
        folder_operation = "setting Windows folder dialog initial folder"
        if not folder_path:
            try:
                folder_path = str(Path.home())
            except (OSError, RuntimeError):
                folder_path = ""
            folder_slot = _IFileDialog_SET_DEFAULT_FOLDER
            folder_operation = "setting Windows folder dialog default folder"
        if folder_path:
            initial_result = int(
                shell32.SHCreateItemFromParsingName(
                    folder_path,
                    None,
                    ctypes.byref(_IID_SHELL_ITEM),
                    ctypes.byref(initial_item),
                )
            )
            if not _hresult_failed(initial_result) and initial_item.value:
                _check_hresult(
                    _call_com(
                        dialog,
                        folder_slot,
                        initial_item,
                        argument_types=(ctypes.c_void_p,),
                    ),
                    folder_operation,
                )

        remaining_seconds = deadline - time.monotonic()
        if cancellation_event.is_set() or remaining_seconds <= 0:
            raise FolderPickUnavailable("Windows folder picker timed out before opening")
        timeout_milliseconds = max(10, math.ceil(remaining_seconds * 1000))
        timeout_timer_identifier = int(
            user32.SetTimer(
                None,
                0,
                timeout_milliseconds,
                close_after_timeout,
            )
        )
        if not timeout_timer_identifier:
            raise FolderPickUnavailable("could not arm Windows folder picker timeout")
        presentation_timer_identifier = int(
            user32.SetTimer(
                None,
                0,
                _WINDOWS_PICKER_PRESENTATION_INTERVAL_MS,
                present_after_show,
            )
        )
        if not presentation_timer_identifier:
            raise FolderPickUnavailable("could not arm Windows folder dialog presentation")
        if not lifecycle.try_begin_show(
            deadline=deadline,
            cancellation_event=cancellation_event,
        ):
            raise FolderPickUnavailable("Windows folder picker timed out before opening")

        show_result = _call_com(
            dialog,
            _IFileDialog_SHOW,
            wintypes.HWND(owner_window),
            argument_types=(wintypes.HWND,),
        )
        if presentation_failures:
            if presentation_close_failures:
                raise FolderPickUnavailable(
                    "could not present or close Windows folder dialog cleanly"
                ) from presentation_close_failures[0]
            raise FolderPickUnavailable(
                "could not present Windows folder dialog visibly"
            ) from presentation_failures[0]
        if timeout_triggered:
            if timeout_failures:
                raise FolderPickUnavailable(
                    "Windows folder picker timed out and could not close cleanly"
                ) from timeout_failures[0]
            raise FolderPickUnavailable(
                f"Windows folder picker timed out after {_WINDOWS_PICKER_TIMEOUT_SECONDS:g} seconds"
            )
        if _unsigned_hresult(show_result) == _HRESULT_CANCELLED:
            raise FolderPickCancelled("folder selection cancelled")
        _check_hresult(show_result, "showing Windows folder dialog")

        _check_hresult(
            _call_com(
                dialog,
                _IFileDialog_GET_RESULT,
                ctypes.byref(selected_item),
                argument_types=(ctypes.POINTER(ctypes.c_void_p),),
            ),
            "reading Windows folder selection",
        )
        _check_hresult(
            _call_com(
                selected_item,
                _IShellItem_GET_DISPLAY_NAME,
                wintypes.DWORD(_SIGDN_FILE_SYSTEM_PATH),
                ctypes.byref(path_pointer),
                argument_types=(wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)),
            ),
            "reading Windows folder path",
        )
        if not path_pointer.value:
            raise FolderPickUnavailable("Windows folder picker returned no path")
        selected_path = ctypes.wstring_at(path_pointer.value).strip()
        if not selected_path:
            raise FolderPickUnavailable("Windows folder picker returned no path")
        return selected_path
    finally:
        if presentation_timer_identifier:
            user32.KillTimer(None, presentation_timer_identifier)
        if timeout_timer_identifier:
            user32.KillTimer(None, timeout_timer_identifier)
        if path_pointer.value:
            ole32.CoTaskMemFree(path_pointer)
        _release_com(selected_item)
        _release_com(initial_item)
        _release_com(dialog_window_interface)
        if owns_apartment:
            _release_com(dialog)
            ole32.CoUninitialize()


def _pick_macos(title: str, initial_directory: str = "") -> str:
    # Keep executable AppleScript constant. The title and current directory are
    # data, not source text, so filesystem characters cannot alter the script.
    script = r"""
on run argv
  set dialogTitle to item 1 of argv
  set initialPath to item 2 of argv
  try
    if initialPath is "" then
      set chosenFolder to choose folder with prompt dialogTitle
    else
      set initialFolder to POSIX file initialPath
      set chosenFolder to choose folder with prompt dialogTitle default location initialFolder
    end if
    return POSIX path of chosenFolder
  on error number -128
    return ""
  end try
end run
"""
    try:
        completed = subprocess.run(
            ["osascript", "-e", script, "--", title, initial_directory],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FolderPickUnavailable("could not open macOS folder picker") from exc
    path = (completed.stdout or "").strip().rstrip("/")
    if not path:
        raise FolderPickCancelled("folder selection cancelled")
    return path


def _pick_linux(title: str, initial_directory: str = "") -> str:
    # Prefer zenity when available; otherwise fail closed with a clear error.
    try:
        command = [
            "zenity",
            "--file-selection",
            "--directory",
            f"--title={title}",
        ]
        if initial_directory:
            command.append(f"--filename={initial_directory}{os.sep}")
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
    except FileNotFoundError as exc:
        raise FolderPickUnavailable(
            "host folder picker requires zenity on this Linux host"
        ) from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FolderPickUnavailable("could not open Linux folder picker") from exc
    if completed.returncode != 0:
        raise FolderPickCancelled("folder selection cancelled")
    path = (completed.stdout or "").strip()
    if not path:
        raise FolderPickCancelled("folder selection cancelled")
    return path
