from __future__ import annotations

import ctypes

from scanner.win_native import (
    APP_USER_MODEL_ID,
    DEFAULT_BORDER_COLOR,
    DWMWCP_DONOTROUND,
    DWMWCP_ROUND,
    DWMWA_BORDER_COLOR,
    DWMWA_USE_IMMERSIVE_DARK_MODE,
    DWMWA_WINDOW_CORNER_PREFERENCE,
    S_OK,
    apply_windows_dwm_frame,
    rgb_to_colorref,
    set_windows_app_id,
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
