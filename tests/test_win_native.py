from __future__ import annotations

import ctypes

from scanner.win_native import (
    ABE_BOTTOM,
    ABM_GETAUTOHIDEBAREX,
    ABM_GETSTATE,
    ABS_AUTOHIDE,
    APP_USER_MODEL_ID,
    DEFAULT_BORDER_COLOR,
    DWMWCP_DONOTROUND,
    DWMWCP_ROUND,
    DWMWA_BORDER_COLOR,
    DWMWA_USE_IMMERSIVE_DARK_MODE,
    DWMWA_WINDOW_CORNER_PREFERENCE,
    HTBOTTOM,
    HTBOTTOMLEFT,
    HTBOTTOMRIGHT,
    HTLEFT,
    HTRIGHT,
    HTTOP,
    HTTOPLEFT,
    HTTOPRIGHT,
    S_OK,
    SWP_FRAMECHANGED,
    WS_CAPTION,
    WS_MAXIMIZEBOX,
    WS_MINIMIZEBOX,
    WS_POPUP,
    WS_SYSMENU,
    WS_THICKFRAME,
    _RECT,
    adjust_maximized_client_rect,
    apply_windows_dwm_frame,
    compute_nchittest_edge,
    enable_windows_native_frameless,
    rgb_to_colorref,
    set_windows_app_id,
    unpack_lparam_xy,
)


class _FakeDwmapi:
    def __init__(self, corner_hr: int = S_OK) -> None:
        self.corner_hr = corner_hr
        self.attrs: list[tuple[int, int, int]] = []
        self.margins: list[tuple[int, int, int, int, int]] = []

    def DwmSetWindowAttribute(self, hwnd, attr, val_ptr, size) -> int:
        attr_id = int(attr.value)
        if attr_id == DWMWA_BORDER_COLOR:
            val = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.c_uint)).contents.value
        else:
            val = ctypes.cast(val_ptr, ctypes.POINTER(ctypes.c_int)).contents.value
        self.attrs.append((int(hwnd.value), attr_id, int(val)))
        if attr_id == DWMWA_WINDOW_CORNER_PREFERENCE:
            return self.corner_hr
        return S_OK

    def DwmExtendFrameIntoClientArea(self, hwnd, margins_ptr) -> int:
        m = margins_ptr._obj
        self.margins.append(
            (int(hwnd.value), m.cxLeftWidth, m.cxRightWidth, m.cyTopHeight, m.cyBottomHeight)
        )
        return S_OK


def test_rgb_to_colorref_uses_bgr_byte_order():
    # Finviz #2c313d -> R=0x2c, G=0x31, B=0x3d -> 0x003D312C
    assert rgb_to_colorref(0x2C, 0x31, 0x3D) == 0x003D312C
    assert DEFAULT_BORDER_COLOR == 0x003D312C


def test_apply_windows_dwm_frame_sets_rounded_corners_dark_border_and_shadow():
    fake = _FakeDwmapi(corner_hr=S_OK)
    ok = apply_windows_dwm_frame(0x1234, rounded=True, dwmapi=fake)
    assert ok is True
    assert fake.attrs == [
        (0x1234, DWMWA_USE_IMMERSIVE_DARK_MODE, 1),
        (0x1234, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND),
        (0x1234, DWMWA_BORDER_COLOR, DEFAULT_BORDER_COLOR),
    ]
    assert fake.margins == [(0x1234, 0, 0, 0, 1)]


def test_apply_windows_dwm_frame_clears_rounding_and_shadow_when_maximized():
    fake = _FakeDwmapi(corner_hr=S_OK)
    ok = apply_windows_dwm_frame(0x1234, rounded=False, dwmapi=fake)
    assert ok is False
    assert (0x1234, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_DONOTROUND) in fake.attrs
    assert fake.margins == [(0x1234, 0, 0, 0, 0)]


def test_apply_windows_dwm_frame_degrades_gracefully_on_unsupported_os_or_zero_hwnd():
    fake = _FakeDwmapi(corner_hr=1)  # non-zero HRESULT (e.g. Windows 10)
    assert apply_windows_dwm_frame(0x1234, rounded=True, dwmapi=fake) is False
    assert apply_windows_dwm_frame(0, rounded=True, dwmapi=fake) is False
    assert apply_windows_dwm_frame(-1, rounded=True, dwmapi=fake) is False


def test_set_windows_app_id_registers_explicit_taskbar_id():
    seen: list[str] = []

    class _FakeShell32:
        def __init__(self, hr: int = S_OK) -> None:
            self.hr = hr

        def SetCurrentProcessExplicitAppUserModelID(self, raw_id) -> int:
            seen.append(str(raw_id.value))
            return self.hr

    assert set_windows_app_id(shell32=_FakeShell32(S_OK)) is True
    assert seen == [APP_USER_MODEL_ID]
    assert set_windows_app_id(shell32=_FakeShell32(1)) is False
    assert set_windows_app_id("", shell32=_FakeShell32(S_OK)) is False


def test_enable_windows_native_frameless_sets_snap_styles_and_is_idempotent():
    class _FakeUser32:
        def __init__(self, initial_style: int) -> None:
            self.style = initial_style
            self.set_calls: list[int] = []
            self.swp_calls: list[int] = []

        def GetWindowLongW(self, hwnd, idx) -> int:
            # Return signed 32-bit value just like real Win32 GetWindowLongW
            return ctypes.c_long(self.style).value

        def SetWindowLongW(self, hwnd, idx, val) -> int:
            prev = self.style
            self.style = int(val.value) & 0xFFFFFFFF
            self.set_calls.append(self.style)
            return prev

        def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags) -> int:
            self.swp_calls.append(int(flags))
            return 1

    # Typical Qt FramelessWindowHint initial style: WS_POPUP without WS_CAPTION / WS_THICKFRAME
    fake = _FakeUser32(WS_POPUP | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    assert enable_windows_native_frameless(0x2222, user32=fake) is True
    assert len(fake.set_calls) == 1
    assert len(fake.swp_calls) == 1
    assert fake.swp_calls[0] & SWP_FRAMECHANGED
    assert not (fake.style & WS_POPUP)
    assert fake.style & WS_CAPTION
    assert fake.style & WS_THICKFRAME
    assert fake.style & WS_MAXIMIZEBOX
    assert fake.style & WS_MINIMIZEBOX
    assert fake.style & WS_SYSMENU

    # Second call with styles already applied must be an idempotent no-op
    assert enable_windows_native_frameless(0x2222, user32=fake) is True
    assert len(fake.set_calls) == 1
    assert len(fake.swp_calls) == 1

    assert enable_windows_native_frameless(0, user32=fake) is False


def test_unpack_lparam_xy_handles_negative_multimonitor_coords():
    def pack(x: int, y: int) -> int:
        return ((y & 0xFFFF) << 16) | (x & 0xFFFF)

    assert unpack_lparam_xy(pack(0, 0)) == (0, 0)
    assert unpack_lparam_xy(pack(2560, 1440)) == (2560, 1440)
    assert unpack_lparam_xy(pack(-1920, -40)) == (-1920, -40)
    assert unpack_lparam_xy(pack(-1, -1)) == (-1, -1)


def test_compute_nchittest_edge_all_8_edges_and_interior():
    args = (-1000, 100, 0, 700, 8)
    assert compute_nchittest_edge(-1000, 100, *args) == HTTOPLEFT
    assert compute_nchittest_edge(-1, 100, *args) == HTTOPRIGHT
    assert compute_nchittest_edge(-1000, 699, *args) == HTBOTTOMLEFT
    assert compute_nchittest_edge(-1, 699, *args) == HTBOTTOMRIGHT
    assert compute_nchittest_edge(-995, 400, *args) == HTLEFT
    assert compute_nchittest_edge(-4, 400, *args) == HTRIGHT
    assert compute_nchittest_edge(-500, 103, *args) == HTTOP
    assert compute_nchittest_edge(-500, 695, *args) == HTBOTTOM
    assert compute_nchittest_edge(-500, 400, *args) is None


def test_adjust_maximized_client_rect_clamps_to_work_area_and_autohide_taskbar():
    class _FakeUser32:
        def __init__(self, zoomed: bool, mon: tuple[int, int, int, int], work: tuple[int, int, int, int]) -> None:
            self.zoomed = zoomed
            self.mon = mon
            self.work = work

        def IsZoomed(self, hwnd) -> int:
            return 1 if self.zoomed else 0

        def MonitorFromWindow(self, hwnd, flags) -> int:
            return 0x99

        def GetMonitorInfoW(self, mon, mi_ptr) -> int:
            mi = mi_ptr._obj
            mi.rcMonitor = _RECT(*self.mon)
            mi.rcWork = _RECT(*self.work)
            return 1

    class _FakeShell32:
        def __init__(self, autohide: bool, edge: int = ABE_BOTTOM) -> None:
            self.autohide = autohide
            self.edge = edge

        def SHAppBarMessage(self, msg, abd_ptr) -> int:
            if msg == ABM_GETSTATE:
                return ABS_AUTOHIDE if self.autohide else 0
            if msg == ABM_GETAUTOHIDEBAREX:
                return 0x777 if abd_ptr._obj.uEdge == self.edge else 0
            return 0

    # Unmaximized: leaves rect untouched
    r0 = _RECT(100, 100, 1100, 700)
    assert adjust_maximized_client_rect(
        0x11, r0, user32=_FakeUser32(False, (0, 0, 2560, 1440), (0, 0, 2560, 1392))
    ) is False
    assert (r0.left, r0.top, r0.right, r0.bottom) == (100, 100, 1100, 700)

    # Maximized with normal bottom taskbar: clamps oversized (-8,-8,2568,1400) to rcWork
    r1 = _RECT(-8, -8, 2568, 1400)
    assert adjust_maximized_client_rect(
        0x11,
        r1,
        user32=_FakeUser32(True, (0, 0, 2560, 1440), (0, 0, 2560, 1392)),
        shell32=_FakeShell32(False),
    ) is True
    assert (r1.left, r1.top, r1.right, r1.bottom) == (0, 0, 2560, 1392)

    # Maximized with auto-hide bottom taskbar: insets bottom edge by 1px so hover reveals it
    r2 = _RECT(-11, -11, 3851, 2171)
    assert adjust_maximized_client_rect(
        0x11,
        r2,
        user32=_FakeUser32(True, (0, 0, 3840, 2160), (0, 0, 3840, 2160)),
        shell32=_FakeShell32(True, edge=ABE_BOTTOM),
    ) is True
    assert (r2.left, r2.top, r2.right, r2.bottom) == (0, 0, 3840, 2159)
