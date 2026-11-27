"""Finviz-inspired graphite dark theme, SVG icon helpers, font pools, and small chrome widgets."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QByteArray, QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractButton,
    QComboBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from scanner.models import AssetCategory, format_pct

APP_ICON_ICO: Path = Path(__file__).resolve().parent / "assets" / "app_icon.ico"
APP_ICON_PNG: Path = Path(__file__).resolve().parent / "assets" / "app_icon.png"

_APP_ICON_CACHE: QIcon | None = None
_SVG_PIXMAP_CACHE: dict[tuple[str, str, int, float], QPixmap] = {}
_SVG_ICON_CACHE: dict[tuple[str, str, int, float], QIcon] = {}
_CAPTION_ICON_CACHE: dict[tuple[str, int], QIcon] = {}


def load_app_icon() -> QIcon:
    """Load and cache the multi-resolution Windows taskbar & window icon."""
    global _APP_ICON_CACHE
    if _APP_ICON_CACHE is not None:
        return _APP_ICON_CACHE
    if APP_ICON_ICO.is_file():
        icon = QIcon(str(APP_ICON_ICO))
        if not icon.isNull():
            _APP_ICON_CACHE = icon
            return icon
    if APP_ICON_PNG.is_file():
        icon = QIcon(str(APP_ICON_PNG))
        _APP_ICON_CACHE = icon
        return icon
    return QIcon()


def _make_svg_pixmap(
    paths_svg: str,
    color: str = "#d8e2f3",
    size: int = 15,
    stroke_width: float = 1.7,
) -> QPixmap:
    key = (paths_svg, color, size, stroke_width)
    cached = _SVG_PIXMAP_CACHE.get(key)
    if cached is not None:
        return cached
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'fill="none" stroke="{color}" stroke-width="{stroke_width}" '
        f'stroke-linecap="round" stroke-linejoin="round">{paths_svg}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    dpr = 2
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.GlobalColor.transparent)
    pm.setDevicePixelRatio(dpr)
    painter = QPainter(pm)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    _SVG_PIXMAP_CACHE[key] = pm
    return pm


def _make_svg_icon(
    paths_svg: str,
    color: str = "#d8e2f3",
    size: int = 15,
    stroke_width: float = 1.7,
) -> QIcon:
    """Render and cache a precision stroke SVG into a HiDPI QIcon."""
    key = (paths_svg, color, size, stroke_width)
    cached = _SVG_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon(_make_svg_pixmap(paths_svg, color=color, size=size, stroke_width=stroke_width))
    _SVG_ICON_CACHE[key] = icon
    return icon


def _make_caption_icon(paths_svg: str, size: int = 14) -> QIcon:
    """Native Windows-style caption button icon with crisp normal & bright hover states."""
    key = (paths_svg, size)
    cached = _CAPTION_ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon()
    icon.addPixmap(
        _make_svg_pixmap(paths_svg, color="#d0d5df", size=size, stroke_width=2.1),
        QIcon.Mode.Normal,
    )
    icon.addPixmap(
        _make_svg_pixmap(paths_svg, color="#ffffff", size=size, stroke_width=2.1),
        QIcon.Mode.Active,
    )
    _CAPTION_ICON_CACHE[key] = icon
    return icon


SVG_SIDEBAR_PANEL = '<rect x="3" y="4" width="18" height="16" rx="2.5"/><line x1="9" y1="4" x2="9" y2="20"/>'
SVG_SEARCH = '<circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/>'
SVG_TREEMAP = '<rect x="3" y="3" width="8" height="8" rx="1.5"/><rect x="13" y="3" width="8" height="8" rx="1.5"/><rect x="3" y="13" width="8" height="8" rx="1.5"/><rect x="13" y="13" width="8" height="8" rx="1.5"/>'
SVG_EQUAL_GLOBE = '<circle cx="12" cy="12" r="9"/><line x1="3.6" y1="9" x2="20.4" y2="9"/><line x1="3.6" y1="15" x2="20.4" y2="15"/><path d="M12 3a12 12 0 0 1 0 18"/><path d="M12 3a12 12 0 0 0 0 18"/>'
SVG_DOLLAR = '<circle cx="12" cy="12" r="9"/><path d="M14.8 9a2.5 2.5 0 0 0-2.5-2h-1a2.3 2.3 0 0 0 0 4.6h1.4a2.3 2.3 0 0 1 0 4.6h-1.2a2.5 2.5 0 0 1-2.5-2"/><line x1="12" y1="5.5" x2="12" y2="18.5"/>'
SVG_CLOCK = '<circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15.5 14"/>'
SVG_ZOOM_RESET = '<circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.2" y2="16.2"/><line x1="8.5" y1="11" x2="13.5" y2="11"/>'
SVG_PIN = '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'
SVG_EXPAND = '<polyline points="4 9 4 4 9 4"/><polyline points="15 4 20 4 20 9"/><polyline points="20 15 20 20 15 20"/><polyline points="9 20 4 20 4 15"/>'
SVG_COLLAPSE = '<polyline points="9 4 9 9 4 9"/><polyline points="20 9 15 9 15 4"/><polyline points="15 20 15 15 20 15"/><polyline points="4 15 9 15 9 20"/>'
SVG_STAR = '<polygon points="12 3 14.8 8.7 21 9.6 16.5 14 17.6 20.2 12 17.2 6.4 20.2 7.5 14 3 9.6 9.2 8.7 12 3"/>'
SVG_WIN_MIN = '<line x1="3.5" y1="12" x2="20.5" y2="12"/>'
SVG_WIN_MAX = '<rect x="4" y="4" width="16" height="16" rx="1.5"/>'
SVG_WIN_RESTORE = '<rect x="4" y="7.5" width="12.5" height="12.5" rx="1.5"/><path d="M7.5 7.5V5.5A1.5 1.5 0 0 1 9 4h9.5A1.5 1.5 0 0 1 20 5.5V15a1.5 1.5 0 0 1-1.5 1.5h-2"/>'
SVG_WIN_CLOSE = '<line x1="4.5" y1="4.5" x2="19.5" y2="19.5"/><line x1="19.5" y1="4.5" x2="4.5" y2="19.5"/>'

SVG_CAT_STOCKS = '<polyline points="3 17 9 11 13 15 21 7"/><polyline points="16 7 21 7 21 12"/>'
SVG_CAT_EU_STOCKS = '<path d="M18 7a7 7 0 1 0 0 10"/><line x1="4" y1="10" x2="14" y2="10"/><line x1="4" y1="14" x2="13" y2="14"/>'
SVG_CAT_ASIA_STOCKS = '<polyline points="6 4 12 12 18 4"/><line x1="12" y1="12" x2="12" y2="20"/><line x1="7" y1="14" x2="17" y2="14"/><line x1="7" y1="17.5" x2="17" y2="17.5"/>'
SVG_CAT_INDEXES = '<circle cx="12" cy="12" r="9"/><line x1="3.6" y1="9" x2="20.4" y2="9"/><line x1="3.6" y1="15" x2="20.4" y2="15"/><path d="M12 3a13 13 0 0 1 0 18"/><path d="M12 3a13 13 0 0 0 0 18"/>'
SVG_CAT_CRYPTOS = '<polygon points="12 2 20 7 20 17 12 22 4 17 4 7"/><polyline points="12 22 12 12 20 7"/><line x1="12" y1="12" x2="4" y2="7"/>'
SVG_CAT_BONDS = '<path d="M12 3l8 4.5v5c0 4.8-3.4 8-8 9.5-4.6-1.5-8-4.7-8-9.5v-5z"/><line x1="9" y1="14" x2="15" y2="8"/>'
SVG_CAT_CURRENCIES = '<path d="M17 3l4 4-4 4"/><path d="M3 11V9a2 2 0 0 1 2-2h16"/><path d="M7 21l-4-4 4-4"/><path d="M21 13v2a2 2 0 0 1-2 2H3"/>'
SVG_CAT_COMMODITIES = '<path d="M12 3c2.5 3 6 5.5 6 10a6 6 0 0 1-12 0c0-2.2 1-4.1 2.4-5.6.2 1.6 1 2.5 2 3-.6-2.5-.1-5.1 1.6-7.4z"/>'

CATEGORY_SVGS: dict[AssetCategory, str] = {
    AssetCategory.STOCKS: SVG_CAT_STOCKS,
    AssetCategory.EU_STOCKS: SVG_CAT_EU_STOCKS,
    AssetCategory.ASIA_STOCKS: SVG_CAT_ASIA_STOCKS,
    AssetCategory.INDEXES: SVG_CAT_INDEXES,
    AssetCategory.CRYPTOS: SVG_CAT_CRYPTOS,
    AssetCategory.BONDS: SVG_CAT_BONDS,
    AssetCategory.CURRENCIES: SVG_CAT_CURRENCIES,
    AssetCategory.COMMODITIES: SVG_CAT_COMMODITIES,
}


class _ChevronComboBox(QComboBox):
    """QComboBox with a crisp custom-drawn downward chevron."""

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#8e95a3"), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        painter.drawLine(QPointF(cx - 3.5, cy - 1.5), QPointF(cx, cy + 2.0))
        painter.drawLine(QPointF(cx, cy + 2.0), QPointF(cx + 3.5, cy - 1.5))
        painter.end()


class _FxStrengthPill(QPushButton):
    """Compact ranked G8 currency strength pill with a proportional meter bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.currency: str = ""
        self._score: float = 0.0
        self._pct_text: str = "—"
        self._ratio: float = 0.0
        self._bar_color: QColor = QColor("#5b6270")
        self.setObjectName("fxStrengthPill")
        self.setCheckable(True)
        self.setFixedHeight(24)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_strength(
        self, currency: str, score: float, ratio: float, bar_color: QColor
    ) -> None:
        clean_score = score if math.isfinite(score) else 0.0
        pct_text = format_pct(score) if math.isfinite(score) else "—"
        clean_ratio = max(0.0, min(1.0, ratio)) if math.isfinite(ratio) else 0.0
        if (
            self.currency == currency
            and self._pct_text == pct_text
            and abs(self._ratio - clean_ratio) < 1e-4
            and self._bar_color.rgba() == bar_color.rgba()
            and abs(self._score - clean_score) < 1e-6
        ):
            return
        self.currency = currency
        self._score = clean_score
        self._pct_text = pct_text
        self._ratio = clean_ratio
        self._bar_color = bar_color
        self.setText(f"{currency} {pct_text}")
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        self.style().drawControl(
            QStyle.ControlElement.CE_PushButtonBevel, opt, painter, self
        )

        w = float(self.width())
        h = float(self.height())
        enabled = self.isEnabled()
        checked = self.isChecked()
        if self.currency and w >= 24.0:
            # Step down 8pt -> 7pt if needed so 2-digit YTD/YoY percentages fit
            # uniformly across all 8 pills without ragged half-dropped numbers.
            text_h = h - 4.0
            gap = 3.5
            avail_w = w - 6.0
            chosen = None
            for pt in (8, 7):
                ccy_font, ccy_fm = _get_ticker_font(pt)
                pct_font = _get_pct_font(pt)
                pct_fm = _FM_PCT.get(pt)
                if pct_fm is None:
                    pct_fm = QFontMetrics(pct_font)
                    _FM_PCT[pt] = pct_fm
                ccy_w = ccy_fm.horizontalAdvance(self.currency)
                pct_w = pct_fm.horizontalAdvance(self._pct_text)
                if ccy_w + gap + pct_w <= avail_w:
                    chosen = (ccy_font, ccy_w, pct_font, pct_w)
                    break

            if chosen is not None:
                ccy_font, ccy_w, pct_font, pct_w = chosen
                total_w = ccy_w + gap + pct_w
                x0 = (w - total_w) / 2.0
                painter.setFont(ccy_font)
                painter.setPen(QColor("#eef2f8") if enabled else QColor("#5c6372"))
                painter.drawText(
                    QRectF(x0, 0.0, ccy_w + 1.0, text_h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    self.currency,
                )
                if not enabled:
                    pct_color = QColor("#5c6372")
                elif self._score > 0.005:
                    pct_color = QColor("#66e489" if checked else "#54db7a")
                elif self._score < -0.005:
                    pct_color = QColor("#ff8488" if checked else "#f2686c")
                else:
                    pct_color = QColor("#b8c0cf" if checked else "#8e95a3")
                painter.setFont(pct_font)
                painter.setPen(pct_color)
                painter.drawText(
                    QRectF(x0 + ccy_w + gap, 0.0, pct_w + 1.0, text_h),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    self._pct_text,
                )
            else:
                ccy_font, _ = _get_ticker_font(7)
                painter.setFont(ccy_font)
                painter.setPen(QColor("#eef2f8") if enabled else QColor("#5c6372"))
                painter.drawText(
                    QRectF(2.0, 0.0, w - 4.0, text_h),
                    Qt.AlignmentFlag.AlignCenter,
                    self.currency,
                )

        # Proportional bottom strength bar
        bar_track_w = max(0.0, w - 8.0)
        if bar_track_w >= 6.0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#2c313d"))
            painter.drawRoundedRect(QRectF(4.0, h - 3.5, bar_track_w, 2.0), 1.0, 1.0)
            if self._ratio > 0.0 and enabled:
                fill_w = max(3.0, bar_track_w * self._ratio)
                painter.setBrush(self._bar_color)
                painter.drawRoundedRect(QRectF(4.0, h - 3.5, fill_w, 2.0), 1.0, 1.0)

        painter.end()


class _IosToggleSwitch(QAbstractButton):
    """Compact iOS-style pill switch (green ON / slate OFF) with smooth knob slide."""

    _TRACK_W = 32
    _TRACK_H = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(self._TRACK_W, self._TRACK_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pos: float = 0.0
        self._hovered: bool = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.toggled.connect(self._on_toggled)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(self._TRACK_W, self._TRACK_H)

    def _on_anim_value(self, value: object) -> None:
        self._pos = float(value)  # type: ignore[arg-type]
        self.update()

    def _on_toggled(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._anim.stop()
            self._pos = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # type: ignore[override]
        was = self.isChecked()
        super().setChecked(checked)
        # When signals are blocked (e.g. during state restore), keep knob synced.
        if self.signalsBlocked() and checked != was:
            self._anim.stop()
            self._pos = 1.0 if checked else 0.0
            self.update()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())
        r = h / 2.0
        t = max(0.0, min(1.0, self._pos))

        # Smoothly blend track from muted graphite-gray (OFF) to iOS green (ON)
        off_c = QColor("#586070") if self._hovered else QColor("#4a505e")
        on_c = QColor("#3dd663") if self._hovered else QColor("#34c759")
        track = QColor(
            round(off_c.red() + (on_c.red() - off_c.red()) * t),
            round(off_c.green() + (on_c.green() - off_c.green()) * t),
            round(off_c.blue() + (on_c.blue() - off_c.blue()) * t),
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0.0, 0.0, w, h), r, r)

        # Crisp white circular thumb with subtle bottom contact shadow
        pad = 2.0
        knob_d = h - 2.0 * pad
        knob_x = pad + t * (w - 2.0 * pad - knob_d)
        p.setBrush(QColor(0, 0, 0, 48))
        p.drawEllipse(QRectF(knob_x, pad + 0.75, knob_d, knob_d))
        p.setBrush(QColor("#ffffff"))
        p.drawEllipse(QRectF(knob_x, pad, knob_d, knob_d))
        p.end()


DARK_STYLESHEET = """
/* ============================================================
   Finviz-faithful modern graphite dark theme.

   Palette sampled from the official Finviz heatmap UI:
   - Canvas / topbar / bottombar backdrop : #1c1f26
   - Elevated full-height sidebar         : #22262f
   - Recessed VIEW AS well                : #13161d
   - Active neutral pill / row highlight  : #3d4351 / #454b5b
   - Tactile inactive controls            : #272b35 (border #383d4a)
   - Primary accent (Finviz cobalt)       : #3291ee
   ============================================================ */

QWidget {
    font-family: "__UI_FONT__", "Segoe UI", Arial, sans-serif;
}

QMainWindow, QFrame#root, QWidget#rightCol {
    background-color: #1c1f26;
    color: #d8dce4;
    font-size: 12px;
}

QFrame#root {
    border: 1px solid #2c313d;
}

QFrame#root[dwmRounded="true"] {
    border: none;
}

QFrame#rootFullscreen {
    background-color: #1c1f26;
    border: none;
}

/* ---- Panels --------------------------------------------------- */

QFrame#titlebar {
    background-color: #1c1f26;
    border: none;
    border-radius: 0px;
}

QFrame#fxStrengthStrip {
    background-color: #1c1f26;
    border: none;
    border-top: 1px solid #262b36;
}

QPushButton#fxStrengthPill {
    background-color: #232833;
    border: 1px solid #2f3543;
    border-radius: 4px;
    padding: 0px 4px;
}

QPushButton#fxStrengthPill:hover {
    background-color: #2b313f;
    border: 1px solid #454d5e;
}

QPushButton#fxStrengthPill:pressed {
    background-color: #1f242e;
    border: 1px solid #3291ee;
}

QPushButton#fxStrengthPill:checked {
    background-color: #22354e;
    border: 1px solid #3291ee;
}

QPushButton#fxStrengthPill:checked:hover {
    background-color: #283f5c;
    border: 1px solid #4ca1f5;
}

QPushButton#fxStrengthPill:disabled {
    background-color: #1e222a;
    border: 1px solid #262b35;
}

QFrame#titleSeparator {
    background-color: #2f3542;
    border: none;
}

QFrame#statusbar {
    background-color: #1c1f26;
    border: none;
    border-radius: 0px;
}

QFrame#sidebar {
    background-color: #22262f;
    border: none;
    border-right: 1px solid #2c313d;
}

QFrame#collapsedRail {
    background-color: #22262f;
    border: none;
    border-right: 1px solid #2c313d;
}

QScrollArea#sidebarScroll,
QScrollArea#sidebarScroll > QWidget,
QWidget#sidebarInner,
QWidget#groupsContainer {
    background-color: #22262f;
    border: none;
}

QFrame#sidebarFooter {
    background-color: #22262f;
    border: none;
    border-top: 1px solid #2d323f;
}

QFrame#sidebarDivider {
    background-color: #2e3340;
    border: none;
}

QFrame#viewAsCard {
    background-color: #13161d;
    border: 1px solid #1b1f29;
    border-radius: 6px;
}

QFrame#viewAsCard > QWidget {
    background: transparent;
}

QFrame#canvasFrame {
    background-color: #1c1f26;
    border: none;
    border-radius: 0px;
}

QFrame#scaleLegend {
    background: transparent;
    border: none;
}

QFrame#glassIsland {
    background-color: #252932;
    border: 1px solid #323744;
    border-radius: 5px;
}

QFrame#glassIsland:hover {
    border: 1px solid #434959;
}

/* Borderless glyph buttons for the title-bar icon cluster. */
QPushButton#iconBtn {
    background: transparent;
    border: none;
    border-radius: 5px;
    color: #8c92a0;
    font-size: 11px;
    font-weight: 500;
    padding: 0px 6px;
}

QPushButton#iconBtn:hover {
    background-color: #2a2f3b;
    color: #f3f5f8;
}

QPushButton#iconBtn:checked {
    background-color: #2d3444;
    color: #4aa3f8;
}

/* ---- Inputs --------------------------------------------------- */

QLineEdit {
    background-color: #252932;
    color: #e4e8f0;
    border: 1px solid #323744;
    border-radius: 5px;
    padding: 3px 10px;
    font-size: 12px;
    selection-background-color: #3291ee;
}

QLineEdit:hover {
    border: 1px solid #434959;
}

QLineEdit:focus {
    border: 1px solid #3291ee;
    background-color: #20242d;
}

QLineEdit#pollInput {
    background: transparent;
    border: none;
    border-radius: 0px;
    padding: 1px 2px;
    font-size: 11px;
    font-weight: 600;
    color: #dce0e8;
}

QLineEdit#pollInput:focus {
    background: transparent;
    border: none;
}

QComboBox#finvizSelect {
    background-color: #272b35;
    color: #dce0e8;
    border: 1px solid #383d4a;
    border-radius: 5px;
    padding: 5px 26px 5px 10px;
    font-size: 12px;
    font-weight: 500;
}

QComboBox#finvizSelect:hover {
    background-color: #2f3441;
    border: 1px solid #495061;
    color: #ffffff;
}

QComboBox#finvizSelect::drop-down {
    border: none;
    width: 24px;
    background: transparent;
}

QComboBox#finvizSelect::down-arrow {
    image: none;
    width: 0px;
    height: 0px;
}

QComboBox QAbstractItemView {
    background-color: #242832;
    color: #dce0e8;
    border: 1px solid #3a404e;
    border-radius: 6px;
    padding: 4px;
    selection-background-color: #3291ee;
    selection-color: #ffffff;
    outline: none;
}

/* ---- Buttons -------------------------------------------------- */

QPushButton {
    background-color: #272b35;
    color: #d0d5df;
    border: 1px solid #383d4a;
    border-radius: 5px;
    padding: 4px 9px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #313643;
    border: 1px solid #495061;
    color: #ffffff;
}

QPushButton:pressed {
    background-color: #21252e;
}

QPushButton:checked {
    background-color: #3291ee;
    border: 1px solid #3291ee;
    color: #ffffff;
    font-weight: 600;
}

QPushButton:disabled {
    color: #5c6372;
    background-color: #1f232c;
    border: 1px solid #2b303c;
}

QPushButton#dockBtn {
    background: transparent;
    border: none;
    border-radius: 5px;
    padding: 0px;
}

QPushButton#dockBtn:hover {
    background-color: #303542;
}

QPushButton#dockBtn:checked {
    background: transparent;
    border: none;
}

QPushButton#dockBtn:checked:hover {
    background-color: #303542;
}

QPushButton#viewAsBtn {
    background: transparent;
    border: none;
    border-radius: 5px;
    color: #7d8494;
    text-align: left;
    padding: 4px 9px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#viewAsBtn:hover {
    background-color: #232833;
    color: #e4e8f0;
}

QPushButton#viewAsBtn:checked {
    background-color: #343a47;
    border: none;
    color: #f4f6fa;
    font-weight: 500;
}

QPushButton#viewAsBtn:checked:hover {
    background-color: #3d4351;
}

QPushButton#sizePillBtn {
    background-color: #272b35;
    border: 1px solid #383d4a;
    border-radius: 5px;
    color: #cfd4de;
    padding: 4px 8px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#sizePillBtn:hover {
    background-color: #313643;
    border: 1px solid #495061;
    color: #ffffff;
}

QPushButton#sizePillBtn:checked {
    background-color: #3291ee;
    border: 1px solid #3291ee;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#sizePillBtn:checked:hover {
    background-color: #3f9bf5;
    border: 1px solid #3f9bf5;
}

QPushButton#dollarVolBtn {
    background-color: #272b35;
    border: 1px solid #383d4a;
    border-radius: 5px;
    color: #cfd4de;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton#dollarVolBtn:hover {
    background-color: #313643;
    border: 1px solid #495061;
    color: #ffffff;
}

QPushButton#dollarVolBtn:checked {
    background-color: #3291ee;
    border: 1px solid #3291ee;
    color: #ffffff;
    font-weight: 600;
}

QPushButton#dollarVolBtn:checked:hover {
    background-color: #3f9bf5;
    border: 1px solid #3f9bf5;
}

QPushButton#mapFilterBtn {
    background: transparent;
    border: none;
    border-radius: 5px;
    color: #cfd4de;
    text-align: left;
    padding: 4px 8px;
    font-size: 12px;
    font-weight: 400;
}

QPushButton#mapFilterBtn:hover {
    background-color: #2d323e;
    color: #ffffff;
}

QPushButton#mapFilterBtn:checked {
    background: transparent;
    border: none;
    color: #dce0e8;
}

QPushButton#mapFilterBtn:checked:hover {
    background-color: #2d323e;
}

QPushButton#mapFilterBtn[pinned="true"] {
    background-color: #454b5b;
    color: #ffffff;
}

QPushButton#mapFilterBtn[pinned="true"]:hover {
    background-color: #4f5668;
}

QPushButton#rowPinBtn {
    background: transparent;
    border: none;
    border-radius: 4px;
    color: #6b7282;
    font-size: 11px;
    font-weight: 600;
    padding: 0px;
}

QPushButton#rowPinBtn:hover {
    background-color: #3291ee;
    color: #ffffff;
}

QPushButton#rowPinBtn[pinned="true"] {
    color: #55a8ff;
}

QPushButton#linkBtn {
    background: transparent;
    border: none;
    color: #7c8496;
    padding: 1px 5px;
    font-size: 10px;
    font-weight: 600;
}

QPushButton#linkBtn:hover {
    color: #e4e8f0;
    background-color: #2e3340;
    border-radius: 4px;
}

QPushButton#moverBtn {
    background: transparent;
    border: none;
    color: #c7cdd8;
    font-size: 11px;
    font-weight: 500;
    text-align: left;
    padding: 1px 4px;
    border-radius: 4px;
}

QPushButton#moverBtn:hover {
    color: #ffffff;
    background-color: #2d323e;
}

QPushButton#moverBtn[kind="gain"] {
    color: #56d47a;
}

QPushButton#moverBtn[kind="lose"] {
    color: #f26c70;
}

/* ---- Window controls: native Windows 11 full-height caption buttons ---- */

QPushButton#winBtn {
    background: transparent;
    border: none;
    border-radius: 0px;
    color: #d0d5df;
    padding: 0px;
}

QPushButton#winBtn:hover,
QPushButton#winBtn[ncHover="true"] {
    background-color: #2d323e;
    color: #ffffff;
}

QPushButton#winBtn:pressed,
QPushButton#winBtn[ncPressed="true"] {
    background-color: #252a35;
}

QPushButton#winCloseBtn {
    background: transparent;
    border: none;
    border-radius: 0px;
    color: #d0d5df;
    padding: 0px;
}

QPushButton#winCloseBtn:hover {
    background-color: #e81123;
    color: #ffffff;
}

QPushButton#winCloseBtn:pressed {
    background-color: #c4101e;
}

/* ---- Scrollbars: ultra-thin, flat, no arrows ----------------- */

QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 2px 1px 2px 0px;
}

QScrollBar::handle:vertical {
    /* #353b48 on the sidebar was 1.35:1 - effectively invisible, so a 31-row
       MAP FILTER list gave no hint that there was more below the fold. */
    background: #5c6478;
    border-radius: 4px;
    min-height: 32px;
}

QScrollBar::handle:vertical:hover {
    background: #7d8699;
}

QScrollBar::handle:vertical:hover {
    background: #4b5264;
}

QScrollBar:horizontal {
    background: transparent;
    height: 5px;
    margin: 0px;
}

QScrollBar::handle:horizontal {
    background: #353b48;
    border-radius: 2px;
    min-width: 28px;
}

QScrollBar::handle:horizontal:hover {
    background: #4b5264;
}

QScrollBar::add-line, QScrollBar::sub-line {
    width: 0px;
    height: 0px;
    border: none;
    background: none;
}

QScrollBar::add-page, QScrollBar::sub-page {
    background: none;
}

QToolTip {
    background-color: #181b22;
    color: #e6eaf2;
    border: 1px solid #353b48;
    border-radius: 6px;
    padding: 6px 8px;
}
"""


_STYLESHEET_CACHE: str | None = None


def _build_stylesheet() -> str:
    """Resolve and cache the active UI font family so Qt never falls back to a condensed font."""
    global _STYLESHEET_CACHE
    if _STYLESHEET_CACHE is None:
        _STYLESHEET_CACHE = DARK_STYLESHEET.replace("__UI_FONT__", _ui_font_family())
    return _STYLESHEET_CACHE


# Pre-cached font pools and reusable colors/pens for >60fps TreemapCanvas painting
_FONT_TICKER: dict[int, QFont] = {}
_FONT_PCT: dict[int, QFont] = {}
_FONT_PRICE: dict[int, QFont] = {}
_FM_TICKER: dict[int, QFontMetrics] = {}
_FM_PCT: dict[int, QFontMetrics] = {}
_FONT_CAT_HDR: dict[int, tuple[QFont, QFontMetrics]] = {}
_FONT_GRP_HDR: dict[int, tuple[QFont, QFontMetrics]] = {}
_TICKER_ADVANCE: dict[tuple[str, int], int] = {}
_FIT_TICKER_CACHE: dict[tuple[str, int, int], tuple[QFont, str]] = {}
_QCOLOR_CACHE: dict[tuple[int, int, int], QColor] = {}

_CLR_BG = QColor("#1c1f26")
_CLR_CAT_BG = QColor("#1c1f26")
_CLR_CAT_HDR = QColor("#1c1f26")
_CLR_CAT_TXT = QColor("#d0d5e0")
_CLR_GRP_HDR = QColor("#232730")
_CLR_GRP_TXT = QColor("#b8bfcc")
_CLR_WHITE = QColor("#ffffff")
_CLR_PCT_TXT = QColor("#f2f5fa")
_CLR_PRICE_TXT = QColor("#cdd7e6")
_CLR_SHADOW = QColor(0, 0, 0, 150)
_PEN_BORDER = QPen(QColor("#1c1f26"), 1.0)
_PEN_HOVER = QPen(QColor("#ffffff"), 2.0)
_CLR_STAR = QColor("#ffd24a")
# Deliberately a different hue from the star: a tile can be both starred and
# alerting, and two identical yellow marks would be unreadable.
_PEN_ALERT = QPen(QColor("#ff8a3d"), 2.0)
# Smallest colour window used in relative-to-sector mode, in percentage points.
# Without a floor, a tightly clustered sector would map a 0.05pp difference onto
# full saturation and the map would look like noise.
RELATIVE_COLOR_FLOOR = 1.0
_UI_FONT: str | None = None


def _ui_font_family() -> str:
    """Prefer Inter when installed, otherwise fall back to the system UI face."""
    global _UI_FONT
    if _UI_FONT is None:
        families = set(QFontDatabase.families())
        _UI_FONT = "Inter" if "Inter" in families else "Segoe UI"
    return _UI_FONT


def _get_ticker_font(pt: int) -> tuple[QFont, QFontMetrics]:
    f = _FONT_TICKER.get(pt)
    if f is None:
        f = QFont(_ui_font_family(), pt, QFont.Weight.Bold)
        _FONT_TICKER[pt] = f
        _FM_TICKER[pt] = QFontMetrics(f)
    return f, _FM_TICKER[pt]


def _ticker_advance(ticker: str, pt: int) -> tuple[QFont, QFontMetrics, int]:
    font, fm = _get_ticker_font(pt)
    akey = (ticker, pt)
    adv = _TICKER_ADVANCE.get(akey)
    if adv is None:
        adv = fm.horizontalAdvance(ticker)
        if len(_TICKER_ADVANCE) >= 16384:
            _TICKER_ADVANCE.clear()
        _TICKER_ADVANCE[akey] = adv
    return font, fm, adv


def _fit_ticker_font(ticker: str, max_pt: int, avail_w: float) -> tuple[QFont, str]:
    """Fit 6-char tickers (forex/crypto) by stepping down font size before eliding."""
    font, fm, adv = _ticker_advance(ticker, max_pt)
    if adv <= avail_w:
        return font, ticker

    if max_pt > 7 and adv > 0:
        pt = max(7, min(max_pt - 1, int(max_pt * avail_w / adv)))
        font, fm, adv = _ticker_advance(ticker, pt)
        while pt > 7 and adv > avail_w:
            pt -= 1
            font, fm, adv = _ticker_advance(ticker, pt)
        if adv <= avail_w:
            return font, ticker

    # Rare elide path: cache by (ticker, pt, int(avail_w))
    iw = int(avail_w)
    ekey = (ticker, font.pointSize(), iw)
    cached = _FIT_TICKER_CACHE.get(ekey)
    if cached is not None:
        return cached
    res = (font, fm.elidedText(ticker, Qt.TextElideMode.ElideRight, max(4, iw)))
    if len(_FIT_TICKER_CACHE) >= 4096:
        _FIT_TICKER_CACHE.clear()
    _FIT_TICKER_CACHE[ekey] = res
    return res


def _get_pct_font(pt: int) -> QFont:
    f = _FONT_PCT.get(pt)
    if f is None:
        f = QFont(_ui_font_family(), pt, QFont.Weight.DemiBold)
        _FONT_PCT[pt] = f
    return f


def _get_price_font(pt: int) -> QFont:
    f = _FONT_PRICE.get(pt)
    if f is None:
        f = QFont(_ui_font_family(), pt)
        _FONT_PRICE[pt] = f
    return f


def _get_cat_header_font(pt: int) -> tuple[QFont, QFontMetrics]:
    entry = _FONT_CAT_HDR.get(pt)
    if entry is None:
        f = QFont(_get_pct_font(pt))
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        entry = (f, QFontMetrics(f))
        _FONT_CAT_HDR[pt] = entry
    return entry


def _get_grp_header_font(pt: int) -> tuple[QFont, QFontMetrics]:
    entry = _FONT_GRP_HDR.get(pt)
    if entry is None:
        f = QFont(_get_pct_font(pt))
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
        entry = (f, QFontMetrics(f))
        _FONT_GRP_HDR[pt] = entry
    return entry


def _get_qcolor(r: int, g: int, b: int) -> QColor:
    key = (r, g, b)
    c = _QCOLOR_CACHE.get(key)
    if c is None:
        if len(_QCOLOR_CACHE) >= 1024:
            _QCOLOR_CACHE.clear()
        c = QColor(r, g, b)
        _QCOLOR_CACHE[key] = c
    return c


