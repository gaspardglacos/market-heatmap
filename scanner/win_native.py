"""Native Windows 11 DWM rounded corners, dark border, and subtle drop shadow.

Pure ctypes wrapper around ``dwmapi.dll`` with zero hard dependency on Windows
headers. Silently no-ops on non-Windows platforms, Qt offscreen tests, and
older Windows 10 builds where ``DWMWA_WINDOW_CORNER_PREFERENCE`` is unsupported.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34

DWMWCP_DEFAULT = 0
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2

S_OK = 0

APP_USER_MODEL_ID = "obscura.market.scanner"


def set_windows_app_id(
    app_id: str = APP_USER_MODEL_ID,
    *,
    shell32: Any = None,
) -> bool:
    """Register an explicit Windows AppUserModelID so the taskbar shows our icon
    instead of grouping under python.exe's default icon. Call before QApplication.
    """
    if not app_id:
        return False
    if shell32 is None:
        if sys.platform != "win32":
            return False
        try:
            shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False
    try:
        hr = shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
        return int(hr) == S_OK
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return False


def rgb_to_colorref(r: int, g: int, b: int) -> int:
    """Pack 8-bit RGB channels into a Win32 COLORREF (0x00BBGGRR)."""
    return ((b & 0xFF) << 16) | ((g & 0xFF) << 8) | (r & 0xFF)


# Matches the Finviz graphite window outline (#2c313d)
DEFAULT_BORDER_COLOR: int = rgb_to_colorref(0x2C, 0x31, 0x3D)


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


def apply_windows_dwm_frame(
    hwnd: int,
    *,
    rounded: bool = True,
    border_color: int = DEFAULT_BORDER_COLOR,
    dwmapi: Any = None,
) -> bool:
    """Apply Windows 11 native rounded corners, dark frame, and drop shadow.

    Returns ``True`` when native rounded corners were successfully enabled for
    ``hwnd`` (so callers can drop a redundant sharp CSS border), and ``False``
    when unrounded, unsupported, or running off Windows.
    """
    if hwnd <= 0:
        return False
    if dwmapi is None:
        if sys.platform != "win32":
            return False
        try:
            dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False

    hwnd_arg = ctypes.c_void_p(hwnd)
    try:
        dark = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(
            hwnd_arg,
            ctypes.c_uint(DWMWA_USE_IMMERSIVE_DARK_MODE),
            ctypes.byref(dark),
            ctypes.sizeof(dark),
        )

        pref = ctypes.c_int(DWMWCP_ROUND if rounded else DWMWCP_DONOTROUND)
        hr_round = dwmapi.DwmSetWindowAttribute(
            hwnd_arg,
            ctypes.c_uint(DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )

        color = ctypes.c_uint(border_color)
        dwmapi.DwmSetWindowAttribute(
            hwnd_arg,
            ctypes.c_uint(DWMWA_BORDER_COLOR),
            ctypes.byref(color),
            ctypes.sizeof(color),
        )

        # A 1px bottom glass margin enables DWM's native drop shadow on a
        # frameless Win11 window without making the opaque Qt client area
        # translucent; reset to 0 when maximized/fullscreen.
        margins = _MARGINS(0, 0, 0, 1 if rounded else 0)
        dwmapi.DwmExtendFrameIntoClientArea(hwnd_arg, ctypes.byref(margins))

        return bool(rounded and hr_round == S_OK)
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return False


def apply_dwm_to_widget(
    widget: Any,
    *,
    rounded: bool = True,
    border_color: int = DEFAULT_BORDER_COLOR,
) -> bool:
    """Apply DWM rounded chrome to a top-level Qt widget on the Windows QPA backend."""
    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.platformName().lower() != "windows":
            return False
        hwnd = int(widget.winId())
    except Exception:
        return False
    return apply_windows_dwm_frame(
        hwnd, rounded=rounded, border_color=border_color
    )
