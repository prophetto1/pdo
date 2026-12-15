from __future__ import annotations

import concurrent.futures
import ctypes
import sys
import threading
from types import SimpleNamespace

import pytest

from app import host_folder_picker

# The suite asserts Windows Common Item Dialog contracts (COM activation,
# STA threading, Win32 window presentation). Off Windows the module must still
# import, but these contracts do not apply.
pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows COM folder picker contracts are Windows-only",
)


@pytest.fixture(autouse=True)
def _fresh_picker_session():
    """Keep the module-level STA session from leaking between tests."""
    host_folder_picker.shutdown_host_folder_picker()
    host_folder_picker._PICKER_SESSION = None
    yield
    host_folder_picker.shutdown_host_folder_picker()
    host_folder_picker._PICKER_SESSION = None


def test_windows_com_guid_layout_is_fixed_width():
    assert ctypes.sizeof(host_folder_picker._Guid) == 16


def test_windows_picker_runs_in_process_on_a_dedicated_sta_thread(monkeypatch):
    caller_thread_id = threading.get_ident()
    captured: dict[str, object] = {}

    def fake_pick_windows_sta(
        title,
        initial_directory,
        owner_window,
        *,
        deadline,
        cancellation_event,
        lifecycle,
    ):
        assert deadline > host_folder_picker.time.monotonic()
        assert not cancellation_event.is_set()
        assert lifecycle is not None
        captured["thread_id"] = threading.get_ident()
        captured["title"] = title
        captured["initial_directory"] = initial_directory
        captured["owner_window"] = owner_window
        return r"E:\pdo-test"

    def fail_if_subprocess_runs(*_args, **_kwargs):
        raise AssertionError("Windows folder picking must not start a subprocess")

    monkeypatch.setattr(
        host_folder_picker,
        "_pick_windows_sta",
        fake_pick_windows_sta,
        raising=False,
    )
    monkeypatch.setattr(host_folder_picker.subprocess, "run", fail_if_subprocess_runs)

    selected = host_folder_picker._pick_windows(
        "Select or create a project folder",
        r"E:\initial",
    )

    assert selected == r"E:\pdo-test"
    assert captured == {
        "thread_id": captured["thread_id"],
        "title": "Select or create a project folder",
        "initial_directory": r"E:\initial",
        "owner_window": 0,
    }
    assert captured["thread_id"] != caller_thread_id


def _install_fake_windows_com(
    monkeypatch,
    *,
    close_results: tuple[int, ...] = (0,),
    cursor_monitor: int = 601,
    dialog_monitor: int = 601,
    dialog_window_sequence: tuple[int, ...] = (501,),
    dpi: int = 96,
    fire_timeout: bool = False,
    foreground_success: bool = True,
    initial_rect: tuple[int, int, int, int] = (0, 0, 320, 500),
    selected_path: str = r"E:\pdo-test",
    set_window_pos_success: bool = True,
    show_result: int = 0,
    post_message_success: bool = True,
    work_area: tuple[int, int, int, int] = (0, 0, 1920, 1080),
) -> list[tuple[object, ...]]:
    events: list[tuple[object, ...]] = []
    path_buffer = ctypes.create_unicode_buffer(selected_path)
    remaining_close_results = list(close_results)
    remaining_dialog_windows = list(dialog_window_sequence)

    def write_pointer(output, value: int) -> None:
        ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value = value

    class FakeOle32:
        @staticmethod
        def CoInitializeEx(_reserved, flags):
            events.append(("initialize", flags))
            return 0

        @staticmethod
        def CoCreateInstance(*arguments):
            write_pointer(arguments[-1], 101)
            events.append(("create",))
            return 0

        @staticmethod
        def CoTaskMemFree(pointer):
            events.append(("free", pointer.value))

        @staticmethod
        def CoUninitialize():
            events.append(("uninitialize",))

    class FakeShell32:
        @staticmethod
        def SHCreateItemFromParsingName(path, _context, _interface_id, output):
            write_pointer(output, 102)
            events.append(("initial-item", path))
            return 0

    class FakeUser32:
        next_timer_identifier = 76

        def __init__(self):
            self.timers: dict[int, tuple[int, object]] = {}

        def SetTimer(self, _window, _requested_identifier, milliseconds, callback):
            identifier = self.next_timer_identifier
            self.next_timer_identifier += 1
            self.timers[identifier] = (milliseconds, callback)
            events.append(("set-timer", identifier, milliseconds))
            return identifier

        def KillTimer(self, _window, identifier):
            self.timers.pop(identifier, None)
            events.append(("kill-timer", identifier))
            return 1

        @staticmethod
        def GetCursorPos(output):
            point = ctypes.cast(
                output,
                ctypes.POINTER(host_folder_picker._Point),
            ).contents
            point.x, point.y = (750, 450)
            events.append(("get-cursor-position", 750, 450))
            return 1

        @staticmethod
        def MonitorFromPoint(point, flags):
            events.append(("monitor-from-point", point.x, point.y, flags))
            return cursor_monitor

        @staticmethod
        def GetWindowThreadProcessId(window, output):
            ctypes.cast(
                output,
                ctypes.POINTER(host_folder_picker.wintypes.DWORD),
            ).contents.value = host_folder_picker.os.getpid()
            events.append(("get-window-identity", scalar(window)))
            return 701

        @staticmethod
        def PostMessageW(window, message, wparam, lparam):
            events.append(("post-message", scalar(window), message, scalar(wparam), scalar(lparam)))
            return int(post_message_success)

        @staticmethod
        def GetWindowRect(window, output):
            rect = ctypes.cast(
                output,
                ctypes.POINTER(host_folder_picker._Rect),
            ).contents
            rect.left, rect.top, rect.right, rect.bottom = initial_rect
            events.append(("get-window-rect", scalar(window)))
            return 1

        @staticmethod
        def MonitorFromWindow(window, flags):
            events.append(("monitor-from-window", scalar(window), flags))
            return dialog_monitor

        @staticmethod
        def GetMonitorInfoW(monitor, output):
            info = ctypes.cast(
                output,
                ctypes.POINTER(host_folder_picker._MonitorInfo),
            ).contents
            info.monitor.left, info.monitor.top, info.monitor.right, info.monitor.bottom = work_area
            info.work.left, info.work.top, info.work.right, info.work.bottom = work_area
            events.append(("get-monitor-info", scalar(monitor)))
            return 1

        @staticmethod
        def GetDpiForWindow(window):
            events.append(("get-dpi", scalar(window)))
            return dpi

        @staticmethod
        def SetWindowPos(window, insert_after, x, y, width, height, flags):
            events.append(
                (
                    "set-window-pos",
                    scalar(window),
                    scalar(insert_after),
                    x,
                    y,
                    width,
                    height,
                    flags,
                )
            )
            return int(set_window_pos_success)

        @staticmethod
        def SetForegroundWindow(window):
            events.append(("set-foreground-window", scalar(window)))
            return int(foreground_success)

        @staticmethod
        def FlashWindowEx(output):
            flash = ctypes.cast(
                output,
                ctypes.POINTER(host_folder_picker._FlashInfo),
            ).contents
            events.append(
                (
                    "flash-window",
                    scalar(flash.window),
                    flash.flags,
                    flash.count,
                    flash.timeout,
                )
            )
            return 1

    fake_user32 = FakeUser32()

    def scalar(value):
        return value.value if hasattr(value, "value") else value

    def fake_call_com(interface, slot, *arguments, argument_types=()):
        del argument_types
        if slot == host_folder_picker._IUnknown_QUERY_INTERFACE:
            write_pointer(arguments[1], 104)
            events.append(("query-iole-window", interface.value))
        elif interface.value == 104 and slot == host_folder_picker._IOleWindow_GET_WINDOW:
            dialog_window = remaining_dialog_windows.pop(0)
            if not remaining_dialog_windows:
                remaining_dialog_windows.append(dialog_window)
            write_pointer(arguments[0], dialog_window)
            events.append(("get-dialog-window", interface.value))
        elif slot == host_folder_picker._IFileDialog_GET_OPTIONS:
            ctypes.cast(
                arguments[0],
                ctypes.POINTER(host_folder_picker.wintypes.DWORD),
            ).contents.value = 0x20000000
            events.append(("get-options", interface.value))
        elif slot == host_folder_picker._IFileDialog_SET_OPTIONS:
            events.append(("set-options", scalar(arguments[0])))
        elif slot == host_folder_picker._IFileDialog_SET_TITLE:
            events.append(("set-title", arguments[0]))
        elif slot == host_folder_picker._IFileDialog_SET_OK_BUTTON_LABEL:
            events.append(("set-ok-label", arguments[0]))
        elif slot == host_folder_picker._IFileDialog_SET_CLIENT_GUID:
            guid = ctypes.cast(
                arguments[0],
                ctypes.POINTER(host_folder_picker._Guid),
            ).contents
            events.append(("set-client-guid", bytes(guid)))
        elif slot == host_folder_picker._IFileDialog_SET_DEFAULT_FOLDER:
            events.append(("set-default-folder", arguments[0].value))
        elif slot == host_folder_picker._IFileDialog_SET_FOLDER:
            events.append(("set-folder", arguments[0].value))
        elif slot == host_folder_picker._IFileDialog_SHOW:
            events.append(("show", scalar(arguments[0])))
            for _attempt in range(100):
                presentation_timers = [
                    (identifier, callback)
                    for identifier, (milliseconds, callback) in fake_user32.timers.items()
                    if milliseconds < 1000
                ]
                if not presentation_timers:
                    break
                for identifier, callback in presentation_timers:
                    callback(None, 0, identifier, 0)
            else:
                raise AssertionError("presentation timer did not reach a terminal state")
            if fire_timeout:
                timeout_identifier, (_milliseconds, timeout_callback) = max(
                    fake_user32.timers.items(),
                    key=lambda item: item[1][0],
                )
                timeout_callback(None, 0, timeout_identifier, 0)
            return show_result
        elif slot == host_folder_picker._IFileDialog_CLOSE:
            events.append(("close", scalar(arguments[0])))
            if remaining_close_results:
                return remaining_close_results.pop(0)
        elif slot == host_folder_picker._IFileDialog_GET_RESULT:
            write_pointer(arguments[0], 103)
            events.append(("get-result",))
        elif slot == host_folder_picker._IShellItem_GET_DISPLAY_NAME:
            write_pointer(arguments[1], ctypes.addressof(path_buffer))
            events.append(("get-display-name", scalar(arguments[0])))
        return 0

    def fake_release_com(interface):
        if interface.value:
            events.append(("release", interface.value))
            interface.value = None

    monkeypatch.setattr(
        host_folder_picker,
        "_windows_libraries",
        lambda: (FakeOle32(), FakeShell32(), fake_user32),
    )
    monkeypatch.setattr(host_folder_picker, "_call_com", fake_call_com)
    monkeypatch.setattr(host_folder_picker, "_release_com", fake_release_com)
    monkeypatch.setattr(host_folder_picker.platform, "system", lambda: "Windows")
    return events


def test_windows_picker_uses_native_folder_mode(monkeypatch):
    events = _install_fake_windows_com(monkeypatch)

    selected = host_folder_picker._pick_windows_sta(
        "Select or create a project folder",
        r"E:\initial",
        4321,
    )

    assert selected == r"E:\pdo-test"
    assert ("initialize", 0x00000006) in events
    assert ("query-iole-window", 101) in events
    client_guid_event = next(event for event in events if event[0] == "set-client-guid")
    assert len(client_guid_event[1]) == 16
    assert events.index(client_guid_event) == events.index(("create",)) + 1
    assert (
        "set-options",
        0x20000000
        | host_folder_picker._FOS_NO_CHANGE_DIRECTORY
        | host_folder_picker._FOS_PICK_FOLDERS
        | host_folder_picker._FOS_FORCE_FILE_SYSTEM
        | host_folder_picker._FOS_PATH_MUST_EXIST,
    ) in events
    assert ("set-title", "Select or create a project folder") in events
    assert ("set-ok-label", "Select Folder") in events
    assert ("initial-item", r"E:\initial") in events
    assert ("set-folder", 102) in events
    assert ("show", 4321) in events
    assert ("set-timer", 76, 600_000) in events
    assert (
        "set-timer",
        77,
        host_folder_picker._WINDOWS_PICKER_PRESENTATION_INTERVAL_MS,
    ) in events
    assert ("kill-timer", 76) in events
    assert ("kill-timer", 77) in events
    assert ("get-dialog-window", 104) in events
    assert ("set-foreground-window", 501) in events
    presentation = next(event for event in events if event[0] == "set-window-pos")
    assert presentation[3:7] == (480, 220, 960, 640)
    assert ("get-display-name", host_folder_picker._SIGDN_FILE_SYSTEM_PATH) in events
    assert events[-5:] == [
        ("release", 103),
        ("release", 102),
        ("release", 104),
        ("release", 101),
        ("uninitialize",),
    ]


def test_windows_picker_uses_local_home_as_first_run_default(monkeypatch):
    events = _install_fake_windows_com(monkeypatch)
    monkeypatch.setattr(host_folder_picker.Path, "home", lambda: host_folder_picker.Path("E:\\"))

    selected = host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert selected == r"E:\pdo-test"
    assert ("initial-item", "E:\\") in events
    assert ("set-default-folder", 102) in events
    assert not any(event[0] == "set-folder" for event in events)


def test_windows_picker_centers_on_cursor_monitor_with_dpi_scaled_minimum(monkeypatch):
    events = _install_fake_windows_com(
        monkeypatch,
        cursor_monitor=701,
        dialog_monitor=601,
        dpi=144,
        work_area=(-2560, 0, 0, 1440),
    )

    selected = host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert selected == r"E:\pdo-test"
    assert (
        "monitor-from-point",
        750,
        450,
        host_folder_picker._MONITOR_DEFAULT_TO_NEAREST,
    ) in events
    assert ("get-monitor-info", 701) in events
    presentation = [
        event
        for event in events
        if event[0] == "set-window-pos" and event[2] == host_folder_picker._HWND_TOPMOST.value
    ][-1]
    assert presentation[3:7] == (-2000, 240, 1440, 960)


def test_windows_picker_retries_until_exact_dialog_window_is_available(monkeypatch):
    events = _install_fake_windows_com(monkeypatch, dialog_window_sequence=(0, 501))

    selected = host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert selected == r"E:\pdo-test"
    assert events.count(("get-dialog-window", 104)) == 2


@pytest.mark.parametrize(
    ("initial_rect", "work_area", "expected_geometry"),
    [
        ((100, 100, 1300, 900), (0, 0, 1920, 1080), (100, 100, 1200, 800)),
        ((0, 0, 320, 500), (0, 0, 800, 600), (32, 32, 736, 536)),
    ],
)
def test_windows_picker_preserves_usable_bounds_and_constrains_small_monitors(
    monkeypatch,
    initial_rect,
    work_area,
    expected_geometry,
):
    events = _install_fake_windows_com(
        monkeypatch,
        initial_rect=initial_rect,
        work_area=work_area,
    )

    selected = host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert selected == r"E:\pdo-test"
    presentation = next(
        event
        for event in events
        if event[0] == "set-window-pos" and event[2] == host_folder_picker._HWND_TOPMOST.value
    )
    assert presentation[3:7] == expected_geometry


def test_windows_picker_immediately_demotes_and_flashes_when_foreground_is_denied(
    monkeypatch,
):
    events = _install_fake_windows_com(
        monkeypatch,
        foreground_success=False,
    )

    selected = host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert selected == r"E:\pdo-test"
    presentations = [event for event in events if event[0] == "set-window-pos"]
    assert len(presentations) == 2
    assert presentations[0][2] == host_folder_picker._HWND_TOPMOST.value
    assert presentations[0][7] == (
        host_folder_picker._SWP_NOACTIVATE | host_folder_picker._SWP_SHOWWINDOW
    )
    assert presentations[1][2] == host_folder_picker._HWND_NOT_TOPMOST.value
    assert presentations[1][7] == (
        host_folder_picker._SWP_NOMOVE
        | host_folder_picker._SWP_NOSIZE
        | host_folder_picker._SWP_NOACTIVATE
    )
    assert ("get-window-identity", 501) in events
    assert (
        "flash-window",
        501,
        host_folder_picker._FLASHW_ALL,
        3,
        0,
    ) in events


def test_windows_picker_closes_if_visible_presentation_fails(monkeypatch):
    events = _install_fake_windows_com(monkeypatch, set_window_pos_success=False)

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="could not present Windows folder dialog visibly",
    ):
        host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert (
        "close",
        ctypes.c_int32(host_folder_picker._HRESULT_CANCELLED).value,
    ) in events


def test_windows_picker_retries_a_failed_presentation_close(monkeypatch):
    failed = ctypes.c_int32(0x80004005).value
    events = _install_fake_windows_com(
        monkeypatch,
        close_results=(failed, 0),
        set_window_pos_success=False,
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="could not present Windows folder dialog visibly",
    ):
        host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    close_events = [event for event in events if event[0] == "close"]
    assert len(close_events) == 2


def test_windows_picker_caps_failed_close_retries_and_posts_exact_window_close(monkeypatch):
    failed = ctypes.c_int32(0x80004005).value
    events = _install_fake_windows_com(
        monkeypatch,
        close_results=(failed,) * 6,
        set_window_pos_success=False,
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="could not present or close Windows folder dialog cleanly",
    ):
        host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert len([event for event in events if event[0] == "close"]) == 6
    assert ("post-message", 501, host_folder_picker._WM_CLOSE, 0, 0) in events


def test_windows_picker_reports_cancel_separately(monkeypatch):
    events = _install_fake_windows_com(
        monkeypatch,
        show_result=ctypes.c_int32(host_folder_picker._HRESULT_CANCELLED).value,
    )

    with pytest.raises(host_folder_picker.FolderPickCancelled):
        host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert ("show", None) in events
    assert events[-2:] == [("release", 101), ("uninitialize",)]


def test_windows_picker_timeout_closes_dialog_on_its_sta_thread(monkeypatch):
    events = _install_fake_windows_com(
        monkeypatch,
        fire_timeout=True,
        show_result=ctypes.c_int32(host_folder_picker._HRESULT_CANCELLED).value,
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="timed out after 600 seconds",
    ):
        host_folder_picker._pick_windows_sta("Select a folder", "", 0)

    assert (
        "close",
        ctypes.c_int32(host_folder_picker._HRESULT_CANCELLED).value,
    ) in events
    assert events[-2:] == [("release", 101), ("uninitialize",)]


def test_windows_picker_does_not_show_after_setup_crosses_deadline(monkeypatch):
    events = _install_fake_windows_com(monkeypatch)
    monotonic_values = iter((0.0, 2.0))
    monkeypatch.setattr(
        host_folder_picker.time,
        "monotonic",
        lambda: next(monotonic_values),
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="timed out before opening",
    ):
        host_folder_picker._pick_windows_sta(
            "Select a folder",
            "",
            0,
            deadline=1.0,
            cancellation_event=threading.Event(),
        )

    assert not any(event[0] == "set-timer" for event in events)
    assert not any(event[0] == "show" for event in events)
    assert events[-2:] == [("release", 101), ("uninitialize",)]


def test_windows_picker_does_not_hide_launch_failure(monkeypatch):
    def fail_to_activate(*_args, **_kwargs):
        raise OSError("COM activation failed")

    monkeypatch.setattr(host_folder_picker, "_pick_windows_sta", fail_to_activate)

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="could not open Windows folder picker",
    ) as raised:
        host_folder_picker._pick_windows("Select a folder")

    assert isinstance(raised.value.__cause__, OSError)


def test_windows_picker_wraps_thread_start_failure(monkeypatch):
    class FailingSession:
        alive = False

        @staticmethod
        def ensure_started(*_args, **_kwargs):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(
        host_folder_picker,
        "_windows_picker_session",
        lambda: FailingSession(),
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="could not start Windows folder picker",
    ) as raised:
        host_folder_picker._pick_windows("Select a folder")

    assert isinstance(raised.value.__cause__, RuntimeError)


def test_windows_picker_is_process_wide_single_flight(monkeypatch):
    first_started = threading.Event()
    release_first = threading.Event()
    invocations = 0
    invocation_lock = threading.Lock()
    first_result: list[str] = []

    def fake_pick_windows_sta(*_args, **_kwargs):
        nonlocal invocations
        with invocation_lock:
            invocations += 1
            invocation = invocations
        if invocation == 1:
            first_started.set()
            assert release_first.wait(0.5)
        return r"E:\pdo-test"

    monkeypatch.setattr(
        host_folder_picker,
        "_pick_windows_sta",
        fake_pick_windows_sta,
    )
    first_call = threading.Thread(
        target=lambda: first_result.append(host_folder_picker._pick_windows("Select a folder"))
    )
    first_call.start()
    assert first_started.wait(0.5)

    try:
        with pytest.raises(
            host_folder_picker.FolderPickUnavailable,
            match="already active",
        ):
            host_folder_picker._pick_windows("Select another folder")
    finally:
        release_first.set()
        first_call.join(0.5)

    assert not first_call.is_alive()
    assert first_result == [r"E:\pdo-test"]
    assert invocations == 1


def test_windows_picker_bounds_worker_wait(monkeypatch):
    captured: dict[str, object] = {}

    class NeverFinishes:
        alive = True

        def __init__(self, future):
            self.future = future

        @staticmethod
        def ensure_started(*_args, **_kwargs):
            return None

        def submit(self, _action):
            captured["submitted"] = True
            return self.future

    def make_session():
        return NeverFinishes(concurrent.futures.Future())

    monkeypatch.setattr(host_folder_picker, "_windows_picker_session", make_session)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_CLOSE_GRACE_SECONDS", 0.05)

    started_at = host_folder_picker.time.monotonic()
    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="did not close after its 0.05-second timeout",
    ):
        host_folder_picker._pick_windows("Select a folder")
    elapsed = host_folder_picker.time.monotonic() - started_at

    assert captured.get("submitted") is True
    assert elapsed < 2.0


def test_windows_picker_signals_worker_when_request_deadline_expires(monkeypatch):
    cancellation_observed = threading.Event()

    def wait_for_cancellation(
        _title,
        _initial_directory,
        _owner_window,
        *,
        deadline,
        cancellation_event,
        lifecycle,
    ):
        assert deadline > host_folder_picker.time.monotonic()
        assert lifecycle is not None
        assert cancellation_event.wait(0.5)
        cancellation_observed.set()
        raise host_folder_picker.FolderPickUnavailable(
            "Windows folder picker timed out before opening"
        )

    monkeypatch.setattr(host_folder_picker, "_pick_windows_sta", wait_for_cancellation)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_CLOSE_GRACE_SECONDS", 0.5)

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="timed out before opening",
    ):
        host_folder_picker._pick_windows("Select a folder")

    assert cancellation_observed.is_set()


def test_windows_picker_revokes_uncommitted_show_before_returning(monkeypatch):
    allow_commit = threading.Event()
    worker_finished = threading.Event()
    show_authorizations: list[bool] = []

    def pause_before_show_commit(
        _title,
        _initial_directory,
        _owner_window,
        *,
        deadline,
        cancellation_event,
        lifecycle,
    ):
        assert cancellation_event.wait(0.5)
        assert allow_commit.wait(0.5)
        show_authorizations.append(
            lifecycle.try_begin_show(
                deadline=deadline,
                cancellation_event=cancellation_event,
            )
        )
        worker_finished.set()
        raise host_folder_picker.FolderPickUnavailable(
            "Windows folder picker timed out before opening"
        )

    monkeypatch.setattr(
        host_folder_picker,
        "_pick_windows_sta",
        pause_before_show_commit,
    )
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_CLOSE_GRACE_SECONDS", 0.01)

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="did not close after its 0.01-second timeout",
    ):
        host_folder_picker._pick_windows("Select a folder")

    allow_commit.set()
    assert worker_finished.wait(0.5)
    assert show_authorizations == [False]


def test_windows_picker_waits_when_show_was_committed_before_timeout(monkeypatch):
    cancellation_observed = threading.Event()

    def pause_after_show_commit(
        _title,
        _initial_directory,
        _owner_window,
        *,
        deadline,
        cancellation_event,
        lifecycle,
    ):
        assert lifecycle.try_begin_show(
            deadline=deadline,
            cancellation_event=cancellation_event,
        )
        assert cancellation_event.wait(0.5)
        cancellation_observed.set()
        assert threading.Event().wait(0.05) is False
        return r"E:\pdo-test"

    monkeypatch.setattr(
        host_folder_picker,
        "_pick_windows_sta",
        pause_after_show_commit,
    )
    # Leave enough scheduling headroom for the worker to commit Show before the
    # request deadline; 10 ms made this race test depend on host load.
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(host_folder_picker, "_WINDOWS_PICKER_CLOSE_GRACE_SECONDS", 0.01)

    started_at = host_folder_picker.time.monotonic()
    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="timed out after 0.1 seconds",
    ):
        host_folder_picker._pick_windows("Select a folder")

    elapsed = host_folder_picker.time.monotonic() - started_at
    assert cancellation_observed.is_set()
    assert elapsed >= 0.05


def test_windows_picker_rejects_empty_success(monkeypatch):
    monkeypatch.setattr(
        host_folder_picker,
        "_pick_windows_sta",
        lambda *_args, **_kwargs: "  ",
    )

    with pytest.raises(
        host_folder_picker.FolderPickUnavailable,
        match="returned no path",
    ):
        host_folder_picker._pick_windows("Select a folder")


def test_macos_picker_passes_title_and_initial_directory_as_argv(monkeypatch):
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="/tmp/selected/\n", stderr="")

    monkeypatch.setattr(host_folder_picker.subprocess, "run", fake_run)
    title = 'Select "screens" \\ review\r\nnext'
    initial_directory = '/tmp/folder\\"\r\nmalicious'

    selected = host_folder_picker._pick_macos(title, initial_directory)

    assert selected == "/tmp/selected"
    command = captured["command"]
    assert isinstance(command, list)
    assert command[:2] == ["osascript", "-e"]
    script = command[2]
    assert "on run argv" in script
    assert title not in script
    assert initial_directory not in script
    assert command[3:] == ["--", title, initial_directory]


def test_windows_picker_session_reuses_one_thread_and_dialog(monkeypatch):
    session = host_folder_picker._WindowsPickerSession()
    initializations: list[int] = []
    dialog_creations: list[int] = []
    released: list[object] = []

    monkeypatch.setattr(
        session,
        "_initialize",
        lambda: initializations.append(threading.get_ident()),
    )
    monkeypatch.setattr(
        session,
        "_create_dialog",
        lambda: dialog_creations.append(threading.get_ident()) or ctypes.c_void_p(1),
    )
    monkeypatch.setattr(session, "_release", lambda dialog: released.append(dialog))

    try:
        session.ensure_started()
        worker_ids = [
            session.submit(lambda: threading.get_ident()).result(timeout=5.0)
            for _ in range(2)
        ]
    finally:
        session.shutdown()

    assert len(set(worker_ids)) == 1
    assert worker_ids[0] != threading.get_ident()
    assert len(initializations) == 1
    assert dialog_creations == initializations
    assert len(released) == 1


def test_windows_picker_session_recovers_after_a_failed_request(monkeypatch):
    session = host_folder_picker._WindowsPickerSession()
    monkeypatch.setattr(session, "_initialize", lambda: None)
    monkeypatch.setattr(session, "_create_dialog", lambda: ctypes.c_void_p(1))
    monkeypatch.setattr(session, "_release", lambda _dialog: None)

    def explode():
        raise RuntimeError("picker body failed")

    try:
        session.ensure_started()
        failing = session.submit(explode)
        with pytest.raises(RuntimeError, match="picker body failed"):
            failing.result(timeout=5.0)
        assert session.submit(lambda: r"E:\after-failure").result(timeout=5.0) == r"E:\after-failure"
    finally:
        session.shutdown()


def test_prewarm_host_folder_picker_is_idempotent(monkeypatch):
    starts: list[int] = []

    class CountingSession:
        alive = False

        def ensure_started(self, *_args, **_kwargs):
            starts.append(1)

        def shutdown(self):
            return None

    monkeypatch.setattr(host_folder_picker.platform, "system", lambda: "Windows")
    monkeypatch.delenv("PDO_FOLDER_PICKER_PREWARM", raising=False)
    monkeypatch.setattr(host_folder_picker, "_PICKER_SESSION", CountingSession())

    assert host_folder_picker.prewarm_host_folder_picker() is True
    assert host_folder_picker.prewarm_host_folder_picker() is True
    assert starts == [1, 1]

    monkeypatch.setenv("PDO_FOLDER_PICKER_PREWARM", "0")
    assert host_folder_picker.prewarm_host_folder_picker() is False


def test_pick_host_folder_never_touches_the_filesystem_for_the_initial_directory(
    monkeypatch,
):
    captured: dict[str, str] = {}

    class ExplodingPath:
        def __init__(self, *_args, **_kwargs):
            raise AssertionError(
                "the request path must not construct or resolve a Path"
            )

    def fake_windows(title, initial_directory=""):
        captured["initial"] = initial_directory
        return r"E:\picked"

    monkeypatch.setattr(host_folder_picker.platform, "system", lambda: "Windows")
    monkeypatch.setattr(host_folder_picker, "_pick_windows", fake_windows)
    monkeypatch.setattr(host_folder_picker, "Path", ExplodingPath)

    selected = host_folder_picker.pick_host_folder(
        initial_directory=r"Z:\dead-mapped-drive\share"
    )

    assert selected == r"E:\picked"
    assert captured["initial"] == r"Z:\dead-mapped-drive\share"
