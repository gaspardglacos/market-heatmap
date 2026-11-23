"""Native Windows 11 DWM rounded corners, drop shadow, and Snap / Aero Snap chrome.

Pure ctypes wrapper around ``dwmapi.dll``, ``user32.dll``, and ``shell32.dll``
with zero hard dependency on Windows headers. Silently no-ops on non-Windows
platforms, Qt offscreen tests, and older Windows 10 builds where Windows 11
DWM attributes are unsupported.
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

# Win32 window style & SetWindowPos constants for native frameless Aero Snap
GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
_NATIVE_FRAMELESS_STYLE_MASK = (
    WS_CAPTION | WS_THICKFRAME | WS_MAXIMIZEBOX | WS_MINIMIZEBOX | WS_SYSMENU
)

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

# Win32 non-client messages and hit-test codes
WM_ACTIVATE = 0x0006
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCMOUSEMOVE = 0x00A0
WM_NCLBUTTONDOWN = 0x00A1
WM_NCLBUTTONUP = 0x00A2
WM_NCLBUTTONDBLCLK = 0x00A3
WM_MOUSEMOVE = 0x0200
WM_LBUTTONUP = 0x0202
WM_NCMOUSELEAVE = 0x02A2
WM_MOUSELEAVE = 0x02A3

HTCLIENT = 1
HTCAPTION = 2
HTMAXBUTTON = 9
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17

MONITOR_DEFAULTTONEAREST = 2
ABM_GETSTATE = 4
ABM_GETAUTOHIDEBAREX = 11
ABS_AUTOHIDE = 1
ABE_LEFT = 0
ABE_TOP = 1
ABE_RIGHT = 2
ABE_BOTTOM = 3

TME_LEAVE = 0x00000002
TME_NONCLIENT = 0x00000010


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


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("rgrc", _RECT * 3),
        ("lppos", ctypes.c_void_p),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_uint),
    ]


class _APPBARDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("hWnd", ctypes.c_void_p),
        ("uCallbackMessage", ctypes.c_uint),
        ("uEdge", ctypes.c_uint),
        ("rc", _RECT),
        ("lParam", ctypes.c_ssize_t),
    ]


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("hwndTrack", ctypes.c_void_p),
        ("dwHoverTime", ctypes.c_uint),
    ]


def unpack_lparam_xy(lparam: int) -> tuple[int, int]:
    """Extract signed 16-bit screen coordinates from a Win32 ``lParam``."""
    x = ctypes.c_short(lparam & 0xFFFF).value
    y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
    return int(x), int(y)


def compute_nchittest_edge(
    x: int,
    y: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    border: int,
) -> int | None:
    """Return a Win32 ``HT*`` resize hit-test code if ``(x, y)`` lies on the border."""
    if border <= 0:
        return None
    on_l = x < left + border
    on_r = x >= right - border
    on_t = y < top + border
    on_b = y >= bottom - border
    if on_t and on_l:
        return HTTOPLEFT
    if on_t and on_r:
        return HTTOPRIGHT
    if on_b and on_l:
        return HTBOTTOMLEFT
    if on_b and on_r:
        return HTBOTTOMRIGHT
    if on_l:
        return HTLEFT
    if on_r:
        return HTRIGHT
    if on_t:
        return HTTOP
    if on_b:
        return HTBOTTOM
    return None


def enable_windows_native_frameless(
    hwnd: int,
    *,
    user32: Any = None,
) -> bool:
    """Ensure a frameless Win32 HWND carries ``WS_CAPTION | WS_THICKFRAME`` (without
    ``WS_POPUP``) so Windows 11 enables Snap Layouts, Aero Snap, Win+Arrow snapping,
    native drag-to-restore from maximized, and smooth OS window animations.

    Pairs with ``WM_NCCALCSIZE`` returning 0 to keep the native title bar hidden.
    Idempotent: skips ``SetWindowPos(SWP_FRAMECHANGED)`` when already configured.
    """
    if hwnd <= 0:
        return False
    if user32 is None:
        if sys.platform != "win32":
            return False
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False

    hwnd_arg = ctypes.c_void_p(hwnd)
    try:
        current = int(user32.GetWindowLongW(hwnd_arg, GWL_STYLE)) & 0xFFFFFFFF
        desired = (current & ~WS_POPUP) | _NATIVE_FRAMELESS_STYLE_MASK
        if desired == current:
            return True
        user32.SetWindowLongW(hwnd_arg, GWL_STYLE, ctypes.c_long(desired))
        user32.SetWindowPos(
            hwnd_arg,
            None,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return True
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return False


def enable_native_frameless_for_widget(widget: Any) -> bool:
    """Apply native Windows 11 Snap/Aero-Snap window styles to a Qt top-level widget."""
    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.platformName().lower() != "windows":
            return False
        hwnd = int(widget.winId())
    except Exception:
        return False
    return enable_windows_native_frameless(hwnd)


def adjust_maximized_client_rect(
    hwnd: int,
    rect: Any,
    *,
    user32: Any = None,
    shell32: Any = None,
) -> bool:
    """Clamp ``WM_NCCALCSIZE``'s ``rgrc[0]`` to the monitor work area when maximized.

    Windows pads maximized ``WS_THICKFRAME`` windows outward by the invisible
    resize border (~8px at 100% DPI, ~11px at 150% DPI). Clamping to ``rcWork``
    prevents clipping the topbar/sidebar off-screen and leaves a 1px trigger
    strip if an auto-hide taskbar occupies that monitor edge.
    """
    if hwnd <= 0:
        return False
    if user32 is None:
        if sys.platform != "win32":
            return False
        try:
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            return False

    hwnd_arg = ctypes.c_void_p(hwnd)
    try:
        if not user32.IsZoomed(hwnd_arg):
            return False
        mon = user32.MonitorFromWindow(hwnd_arg, MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(ctypes.c_void_p(int(mon)), ctypes.byref(mi)):
            return False
        work = mi.rcWork
        mon_rc = mi.rcMonitor
        rect.left = work.left
        rect.top = work.top
        rect.right = work.right
        rect.bottom = work.bottom

        # If work area equals full monitor rect, check for an auto-hide taskbar
        # on this monitor and inset that edge by 1px so hover still reveals it.
        if (
            work.left == mon_rc.left
            and work.top == mon_rc.top
            and work.right == mon_rc.right
            and work.bottom == mon_rc.bottom
        ):
            if shell32 is None and sys.platform == "win32":
                try:
                    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
                except (AttributeError, OSError):
                    shell32 = None
            if shell32 is not None:
                abd = _APPBARDATA()
                abd.cbSize = ctypes.sizeof(_APPBARDATA)
                if int(shell32.SHAppBarMessage(ABM_GETSTATE, ctypes.byref(abd))) & ABS_AUTOHIDE:
                    for edge in (ABE_BOTTOM, ABE_TOP, ABE_LEFT, ABE_RIGHT):
                        q = _APPBARDATA()
                        q.cbSize = ctypes.sizeof(_APPBARDATA)
                        q.uEdge = edge
                        q.rc = mon_rc
                        if shell32.SHAppBarMessage(ABM_GETAUTOHIDEBAREX, ctypes.byref(q)):
                            if edge == ABE_BOTTOM:
                                rect.bottom -= 1
                            elif edge == ABE_TOP:
                                rect.top += 1
                            elif edge == ABE_LEFT:
                                rect.left += 1
                            elif edge == ABE_RIGHT:
                                rect.right -= 1
                            break
        return True
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return False


def get_window_hit_geometry(
    hwnd: int,
) -> tuple[tuple[int, int, int, int], tuple[int, int], int, bool] | None:
    """Return ``((left, top, right, bottom), (client_x, client_y), dpi, is_zoomed)``
    in physical screen coordinates for ``WM_NCHITTEST``.
    """
    if hwnd <= 0 or sys.platform != "win32":
        return None
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd_arg = ctypes.c_void_p(hwnd)
        wr = _RECT()
        if not user32.GetWindowRect(hwnd_arg, ctypes.byref(wr)):
            return None
        origin = _POINT(0, 0)
        if not user32.ClientToScreen(hwnd_arg, ctypes.byref(origin)):
            origin = _POINT(wr.left, wr.top)
        try:
            dpi = int(user32.GetDpiForWindow(hwnd_arg)) or 96
        except AttributeError:
            dpi = 96
        is_zoomed = bool(user32.IsZoomed(hwnd_arg))
        return (
            (int(wr.left), int(wr.top), int(wr.right), int(wr.bottom)),
            (int(origin.x), int(origin.y)),
            dpi,
            is_zoomed,
        )
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return None


def track_nonclient_mouse_leave(hwnd: int) -> bool:
    """Request ``WM_NCMOUSELEAVE`` so custom ``HTMAXBUTTON`` hover clears cleanly."""
    if hwnd <= 0 or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        tme = _TRACKMOUSEEVENT(
            cbSize=ctypes.sizeof(_TRACKMOUSEEVENT),
            dwFlags=TME_NONCLIENT | TME_LEAVE,
            hwndTrack=ctypes.c_void_p(hwnd),
            dwHoverTime=0,
        )
        return bool(user32.TrackMouseEvent(ctypes.byref(tme)))
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError):
        return False
