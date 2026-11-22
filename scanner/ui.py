from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import math
from pathlib import Path
import threading
import time

from PySide6.QtCore import QByteArray, QEasingCurve, QEvent, QPoint, QPointF, QRect, QRectF, QSettings, QSize, Qt, QThread, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QGuiApplication,
    QIcon,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from scanner.models import (
    AssetCategory,
    AssetItem,
    ColorMode,
    FilterState,
    G8_CURRENCIES,
    G8_CURRENCY_NAMES,
    SizeMode,
    Timeframe,
    TIMEFRAME_COLOR_SCALE,
    asset_page_url,
    change_to_rgb,
    color_stops,
    compute_fx_strength,
    compute_top_movers,
    filter_assets,
    format_market_cap,
    format_pct,
    format_price,
    toggle_pinned_group,
)
from scanner.session import (
    DEFAULT_CLOCK,
    SessionClock,
    SessionFreezer,
    SessionState,
    session_label,
)
from scanner.te_client import TradingEconomicsClient
from scanner.treemap import Rect, TileBox, TreemapLayout, compute_treemap
from scanner.volume_client import fetch_dollar_volumes
from scanner.win_native import apply_dwm_to_widget

def _make_svg_pixmap(
    paths_svg: str,
    color: str = "#d8e2f3",
    size: int = 15,
    stroke_width: float = 1.7,
) -> QPixmap:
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
    return pm


def _make_svg_icon(
    paths_svg: str,
    color: str = "#d8e2f3",
    size: int = 15,
    stroke_width: float = 1.7,
) -> QIcon:
    """Render a precision stroke SVG into a HiDPI QIcon."""
    return QIcon(_make_svg_pixmap(paths_svg, color=color, size=size, stroke_width=stroke_width))


def _make_caption_icon(paths_svg: str, size: int = 14) -> QIcon:
    """Native Windows-style caption button icon with crisp normal & bright hover states."""
    icon = QIcon()
    icon.addPixmap(
        _make_svg_pixmap(paths_svg, color="#d0d5df", size=size, stroke_width=2.1),
        QIcon.Mode.Normal,
    )
    icon.addPixmap(
        _make_svg_pixmap(paths_svg, color="#ffffff", size=size, stroke_width=2.1),
        QIcon.Mode.Active,
    )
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
SVG_CAT_INDEXES = '<circle cx="12" cy="12" r="9"/><line x1="3.6" y1="9" x2="20.4" y2="9"/><line x1="3.6" y1="15" x2="20.4" y2="15"/><path d="M12 3a13 13 0 0 1 0 18"/><path d="M12 3a13 13 0 0 0 0 18"/>'
SVG_CAT_CRYPTOS = '<polygon points="12 2 20 7 20 17 12 22 4 17 4 7"/><polyline points="12 22 12 12 20 7"/><line x1="12" y1="12" x2="4" y2="7"/>'
SVG_CAT_BONDS = '<path d="M12 3l8 4.5v5c0 4.8-3.4 8-8 9.5-4.6-1.5-8-4.7-8-9.5v-5z"/><line x1="9" y1="14" x2="15" y2="8"/>'
SVG_CAT_CURRENCIES = '<path d="M17 3l4 4-4 4"/><path d="M3 11V9a2 2 0 0 1 2-2h16"/><path d="M7 21l-4-4 4-4"/><path d="M21 13v2a2 2 0 0 1-2 2H3"/>'
SVG_CAT_COMMODITIES = '<path d="M12 3c2.5 3 6 5.5 6 10a6 6 0 0 1-12 0c0-2.2 1-4.1 2.4-5.6.2 1.6 1 2.5 2 3-.6-2.5-.1-5.1 1.6-7.4z"/>'

CATEGORY_SVGS: dict[AssetCategory, str] = {
    AssetCategory.STOCKS: SVG_CAT_STOCKS,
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
        self.currency = currency
        self._score = score if math.isfinite(score) else 0.0
        self._pct_text = format_pct(score) if math.isfinite(score) else "—"
        self._ratio = max(0.0, min(1.0, ratio)) if math.isfinite(ratio) else 0.0
        self._bar_color = bar_color
        self.setText(f"{currency} {self._pct_text}")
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

QPushButton#winBtn:hover {
    background-color: #2d323e;
    color: #ffffff;
}

QPushButton#winBtn:pressed {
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
    width: 5px;
    margin: 2px 1px 2px 0px;
}

QScrollBar::handle:vertical {
    background: #353b48;
    border-radius: 2px;
    min-height: 28px;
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


def _build_stylesheet() -> str:
    """Resolve the active UI font family so Qt never falls back to a condensed font."""
    return DARK_STYLESHEET.replace("__UI_FONT__", _ui_font_family())


class VolumeWorker(QThread):
    """Background worker refreshing dollar volume via yfinance without blocking live price polling."""

    volumes_ready = Signal(dict)

    def __init__(self, refresh_seconds: float = 120.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._refresh_seconds = max(30.0, refresh_seconds)
        self._items: list[AssetItem] = []
        self._stop = False
        self._wake = threading.Event()
        self._has_initial = False

    def submit_items(self, items: list[AssetItem]) -> None:
        with self._lock:
            self._items = list(items)
            should_wake = not self._has_initial and bool(items)
        if should_wake:
            self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
        self._wake.set()

    def run(self) -> None:
        while True:
            self._wake.wait(timeout=self._refresh_seconds)
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                items = list(self._items)
            if not items:
                continue
            try:
                vols = fetch_dollar_volumes(items)
                if vols:
                    self._has_initial = True
                    self.volumes_ready.emit(vols)
            except Exception:
                pass


def _remaining_wait(cycle_start: float, interval: float, now: float) -> float:
    """Seconds until the next fixed-cadence tick (0 when the cycle overran)."""
    return max(0.0, cycle_start + interval - now)


class ScannerWorker(QThread):
    snapshot_ready = Signal(list, str)
    status_changed = Signal(str)
    category_health_ready = Signal(dict)
    startup_progress = Signal(int, int)

    def __init__(
        self,
        obscura_bin: str = "obscura",
        poll_interval: float = 5.0,
        refresh_minutes: float = 45.0,
        recycle_hours: float = 6.0,
    ) -> None:
        super().__init__()
        self.obscura_bin = obscura_bin
        self._lock = threading.Lock()
        self._poll_interval = max(5.0, poll_interval)
        self._enabled_categories: set[AssetCategory] = set(AssetCategory)
        self._stop_requested = False
        self._wake_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client = TradingEconomicsClient(
            obscura_bin=obscura_bin,
            refresh_minutes=refresh_minutes,
            recycle_hours=recycle_hours,
        )

    def set_enabled_categories(self, categories: set[AssetCategory]) -> None:
        with self._lock:
            self._enabled_categories = set(categories)
        self.wake()

    def set_poll_interval(self, seconds: float) -> None:
        with self._lock:
            self._poll_interval = max(5.0, seconds)
        self.wake()

    def wake(self) -> None:
        if self._loop is not None and self._wake_event is not None:
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass

    def _emit_startup_progress(self, opened: int, total: int) -> None:
        self.startup_progress.emit(opened, total)

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
        self.wake()

    def force_cleanup(self) -> None:
        self._client.close_sync()

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._wake_event = asyncio.Event()
        try:
            loop.run_until_complete(self._run_loop())
        finally:
            # Let pending cancellations/close coroutines finish before the loop
            # dies, otherwise half-closed websockets and subprocess pipes are left
            # for interpreter finalization to untangle (that is the multi-second
            # delay users see after the window disappears).
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            self._client.close_sync()
            loop.close()
            self._loop = None

    async def _run_loop(self) -> None:
        self.status_changed.emit("Loading live market data...")
        try:
            ready_ms = await self._client.start()
            self.status_changed.emit("Connecting to live feeds...")
        except Exception as exc:
            self.status_changed.emit(f"Startup error: {exc}")
            return

        try:
            while True:
                with self._lock:
                    if self._stop_requested:
                        break
                    cats = set(self._enabled_categories)
                    interval = self._poll_interval

                cycle_start = time.perf_counter()
                if cats:
                    result = await self._client.poll_categories(
                        cats, on_progress=self._emit_startup_progress
                    )
                    if result.items:
                        self.snapshot_ready.emit(result.items, result.status)
                    else:
                        self.status_changed.emit(result.status)
                    self.category_health_ready.emit(result.health)
                else:
                    await self._client.close_disabled_tabs(set())
                    self.snapshot_ready.emit([], "No categories selected")
                    self.category_health_ready.emit({})

                # Fixed cadence: the next tick lands at cycle_start + interval,
                # so poll duration no longer stretches the refresh cycle.
                assert self._wake_event is not None
                remaining = _remaining_wait(cycle_start, interval, time.perf_counter())
                if remaining > 0.0:
                    self._wake_event.clear()
                    try:
                        await asyncio.wait_for(self._wake_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
        finally:
            await self._client.close()


# Pre-cached font pools and reusable colors/pens for >60fps TreemapCanvas painting
_FONT_TICKER: dict[int, QFont] = {}
_FONT_PCT: dict[int, QFont] = {}
_FONT_PRICE: dict[int, QFont] = {}
_FM_TICKER: dict[int, QFontMetrics] = {}
_FM_PCT: dict[int, QFontMetrics] = {}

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


def _fit_ticker_font(ticker: str, max_pt: int, avail_w: float) -> tuple[QFont, str]:
    """Fit 6-char tickers (forex/crypto) by stepping down font size before eliding."""
    font, fm = _get_ticker_font(max_pt)
    adv = fm.horizontalAdvance(ticker)
    if adv <= avail_w:
        return font, ticker
    if max_pt > 7 and adv > 0:
        pt = max(7, min(max_pt - 1, int(max_pt * avail_w / adv)))
        font, fm = _get_ticker_font(pt)
        while pt > 7 and fm.horizontalAdvance(ticker) > avail_w:
            pt -= 1
            font, fm = _get_ticker_font(pt)
        if fm.horizontalAdvance(ticker) <= avail_w:
            return font, ticker
    return font, fm.elidedText(ticker, Qt.TextElideMode.ElideRight, max(4, int(avail_w)))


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


class TreemapCanvas(QWidget):
    zoom_changed = Signal(float)
    # (category, group) — the window decides how to apply the pin.
    pin_toggled = Signal(object, str)
    # Double-clicked tile; the window resolves and opens its page.
    asset_activated = Signal(object)
    # Ctrl+clicked tile; the window toggles its watchlist membership.
    watch_toggled = Signal(object)

    MIN_ZOOM = 1.0
    MAX_ZOOM = 10.0
    # Pin affordance is a small square at the right edge of a group header.
    PIN_SIZE = 13.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        # paintEvent fills every pixel itself, so tell Qt not to erase the
        # background first: that redundant clear doubled the surface work per
        # frame and produced visible flashing while dragging.
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._items: list[AssetItem] = []
        self._size_mode: SizeMode = SizeMode.MARKET_CAP
        self._timeframe: Timeframe = Timeframe.D1
        self._layout: TreemapLayout = TreemapLayout([], [], [])
        self._tile_cache: list[tuple[TileBox, QColor, str, str]] = []
        self._hovered_id: str | None = None
        # Sector-header pin affordance: the group whose header is hovered, and
        # the group/category whose pin was just clicked (emitted to the window).
        self._hovered_group: tuple[AssetCategory, str] | None = None
        self._pin_button = QRectF()
        self._pinned_groups: dict[AssetCategory, str] = {}
        self._watchlist: set[str] = set()
        # Absolute percent beyond which a tile is ringed. None means off.
        self._alert_threshold: float | None = None
        self._alert_ids: set[str] = set()
        self._color_mode: ColorMode = ColorMode.PERCENT
        # Last derived colour window, exposed so the legend can label it.
        self._last_relative_scale: float | None = None
        # Unfiltered list used for relative-mode sector baselines. None means
        # fall back to whatever is currently visible.
        self._universe: list[AssetItem] | None = None
        self._status_overlay: str = "Loading live market data..."
        self._session_note: str = ""
        # Transient on-canvas message, for feedback when the status bar is hidden.
        self._toast_text: str = ""
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)

        # Startup loading state: rotating spinner + text until the first snapshot
        self._loading = True
        self._loading_angle = 0
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(80)
        self._loading_timer.timeout.connect(self._step_loading)
        self._loading_timer.start()
        self._loading_progress: tuple[int, int] | None = None

        # Smooth scroll-zoom and pan state
        self._zoom: float = 1.0
        self._target_zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._target_pan_x: float = 0.0
        self._target_pan_y: float = 0.0

        self._drag_active: bool = False
        self._drag_moved: bool = False
        self._drag_last_pos: QPointF | None = None

        # Multi-layer QPixmap cache for 60+ fps zoom/pan & instant hover
        self._layout_version: int = 0
        self._settled_pixmap: QPixmap | None = None
        self._settled_key: tuple[int, int, int, int, int, int] | None = None
        self._settled_zoom: float = 1.0
        self._settled_pan_x: float = 0.0
        self._settled_pan_y: float = 0.0
        self._settled_version: int = -1

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._step_zoom_animation)

        # While zooming/panning the tiles are re-projected every frame. Shaping
        # text on each frame dominated the frame cost (~80% of paint time at 600
        # tiles), so labels are rasterised once per size bucket and then scaled
        # into the tile's live rect. The cache is only a source resolution; the
        # drawn size always follows the tile exactly, so text never snaps.
        self._label_cache: dict[tuple[str, int, int, str, str], QPixmap] = {}
        # Hover state deduped to the last queried pixel so _hit_test does not run
        # on every mouse-move event.
        self._last_hit_pos: QPointF | None = None

    def set_data(
        self,
        items: list[AssetItem],
        size_mode: SizeMode,
        timeframe: Timeframe,
        empty_message: str | None = None,
        has_source_data: bool = False,
    ) -> None:
        self._items = items
        self._size_mode = size_mode
        self._timeframe = timeframe
        if empty_message is not None:
            self._status_overlay = empty_message
        # Only real data ends the loading screen. Restoring saved settings
        # (size mode / timeframe) repaints an empty canvas during __init__,
        # which must not kill the startup spinner or its progress bar.
        # ``has_source_data`` separates "the feed is empty" from "a filter hid
        # everything": the latter must end loading too, or a persisted
        # watch_only with an empty watchlist leaves the spinner turning forever.
        if items or has_source_data:
            if self._loading:
                self.set_loading(False)
            self._loading_progress = None
        self._recompute()
        self.update()

    def set_overlay_message(self, message: str) -> None:
        self._status_overlay = message
        if not self._items:
            self.update()

    def set_loading(self, loading: bool) -> None:
        if loading == self._loading:
            return
        self._loading = loading
        if loading:
            self._loading_timer.start()
        else:
            self._loading_timer.stop()
        self.update()

    def set_loading_progress(self, opened: int, total: int) -> None:
        self._loading_progress = (opened, max(0, total))
        if self._loading:
            self.update()

    def _step_loading(self) -> None:
        if not self._loading:
            self._loading_timer.stop()
            return
        self._loading_angle = (self._loading_angle + 40) % 360
        self.update()

    def _paint_loading(self, painter: QPainter) -> None:
        """Unmissable startup loading state: big spinner ring, bold text, and a
        progress bar fed by real per-feed milestones.

        While tabs open (or before the first tab reports), the determinate feed
        counter has nothing to show yet, so the bar falls back to an endless
        striped marquee band instead of an empty track."""
        cw = float(self.width())
        ch = float(self.height())
        cy = ch / 2.0 - 34.0
        r = 26.0
        ring = QRectF(cw / 2.0 - r, cy - r, 2.0 * r, 2.0 * r)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Dark track ring first so the spinner reads as a circle, then the bright arc
        painter.setPen(QPen(QColor("#2a3244"), 5.0))
        painter.drawArc(ring, 0, 360 * 16)
        pen = QPen(QColor("#c3d2ee"), 5.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(ring, int(-self._loading_angle * 16), -100 * 16)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        painter.setPen(_CLR_PRICE_TXT)
        painter.setFont(_get_ticker_font(14)[0])
        painter.drawText(
            QRectF(0.0, cy + r + 18.0, cw, 30.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            self._status_overlay,
        )

        # Prominent progress bar: a real bounded fill from real milestones
        # (N of 4 feeds ready), or an endless striped band until the first
        # milestone lands so the bar never reads as a frozen empty track.
        opened, total = self._loading_progress or (0, 0)
        frac = max(0.0, min(1.0, opened / total)) if total > 0 else 0.0
        bw, bh = 280.0, 7.0
        bx = (cw - bw) / 2.0
        by = cy + r + 18.0 + 34.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#232b3a"))
        painter.drawRoundedRect(QRectF(bx, by, bw, bh), 3.5, 3.5)
        if total > 0:
            if frac > 0.0:
                painter.setBrush(QColor("#7fb0f0"))
                painter.drawRoundedRect(QRectF(bx, by, bw * frac, bh), 3.5, 3.5)
        else:
            # Indeterminate marquee: a bright band bouncing inside the track
            # (constant ~5.2s round trip, derived from the spinner's angle).
            band_w = bw * 0.32
            phase = (self._loading_angle / 360.0) % 1.0
            tri = 1.0 - abs(1.0 - 2.0 * phase)
            painter.setBrush(QColor("#7fb0f0"))
            painter.drawRoundedRect(
                QRectF(bx + (bw - band_w) * tri, by, band_w, bh), 3.5, 3.5
            )
        painter.setBrush(Qt.BrushStyle.NoBrush)

        caption = f"{opened} of {total} feeds connected" if total > 0 else ""
        painter.setPen(_CLR_CAT_TXT)
        painter.setFont(_get_price_font(11))
        painter.drawText(
            QRectF(0.0, by + bh + 8.0, cw, 24.0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            caption,
        )

    def _recompute(self) -> None:
        self._layout = compute_treemap(
            self._items,
            float(self.width()),
            float(self.height()),
            self._size_mode,
            pinned_groups=self._pinned_groups,
        )
        tf = self._timeframe
        threshold = self._alert_threshold
        color_mode = self._color_mode
        averages = (
            self._sector_averages()
            if color_mode is ColorMode.RELATIVE_SECTOR
            else {}
        )
        # Relative values are percentage POINTS against a sector average, a far
        # narrower band than a raw price move. Using the timeframe window (up to
        # +-35%) left a 6pp laggard barely red and the rest of the sector
        # visually identical, so the window is derived from the spread actually
        # present, with a floor so a quiet market cannot amplify noise.
        scale: float | None = None
        if color_mode is ColorMode.RELATIVE_SECTOR:
            spread = 0.0
            for tb in self._layout.tiles:
                rel = self._relative_pct(
                    tb.item, tb.item.pct_for(tf), averages
                )
                if rel is not None and math.isfinite(rel):
                    spread = max(spread, abs(rel))
            scale = max(RELATIVE_COLOR_FLOOR, spread)
        self._last_relative_scale = scale if color_mode is ColorMode.RELATIVE_SECTOR else None

        alert_ids: set[str] = set()
        cache: list[tuple[TileBox, QColor, str, str]] = []
        for tb in self._layout.tiles:
            item = tb.item
            pct = item.pct_for(tf)
            fill_pct = pct
            if color_mode is ColorMode.RELATIVE_SECTOR:
                fill_pct = self._relative_pct(item, pct, averages)
            cr, cg, cb = change_to_rgb(
                fill_pct, item.category, tf, scale=scale
            )
            # ALWAYS the real move, whatever the colour encodes.
            pct_txt = format_pct(pct)
            if item.price is not None:
                unit = "%" if item.category == AssetCategory.BONDS else ""
                price_txt = format_price(item.price, item.category, item.ticker) + unit
            else:
                price_txt = ""
            # Flags follow the ACTIVE timeframe, so switching 1D -> YTD
            # re-evaluates them rather than leaving stale rings behind.
            if threshold is not None and pct is not None and abs(pct) >= threshold:
                alert_ids.add(item.id)
            cache.append((tb, QColor(cr, cg, cb), pct_txt, price_txt))
        self._alert_ids = alert_ids
        self._tile_cache = cache
        self._layout_version += 1
        self._settled_pixmap = None
        self._settled_key = None
        # Tile positions moved, so the cached hover pixel is stale.
        self._last_hit_pos = None

        self._target_pan_x, self._target_pan_y = self._clamp_pan(
            self._target_pan_x, self._target_pan_y, self._target_zoom
        )
        self._pan_x, self._pan_y = self._clamp_pan(self._pan_x, self._pan_y, self._zoom)
        self.update() # Ensure immediate refresh after data change

    def _warm_base_cache(self) -> None:
        # DEPRECATED: Base map caching removed to ensure 100% real-time crisp updates
        pass

    def _clamp_pan(self, px: float, py: float, zoom: float) -> tuple[float, float]:
        max_x = max(0.0, float(self.width()) * (zoom - 1.0))
        max_y = max(0.0, float(self.height()) * (zoom - 1.0))
        return max(0.0, min(max_x, px)), max(0.0, min(max_y, py))

    def _to_view_rect(self, r: Rect) -> QRectF:
        z = self._zoom
        return QRectF(
            r.x * z - self._pan_x,
            r.y * z - self._pan_y,
            r.w * z,
            r.h * z,
        )

    def zoom_toward(self, factor: float, anchor: QPointF | None = None) -> None:
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        ax = anchor.x() if anchor is not None else w * 0.5
        ay = anchor.y() if anchor is not None else h * 0.5

        old_z = self._target_zoom
        new_z = max(self.MIN_ZOOM, min(self.MAX_ZOOM, old_z * factor))
        if abs(new_z - 1.0) < 0.03:
            new_z = 1.0

        # Anchor virtual coordinates under the cursor
        ux = (ax + self._target_pan_x) / (w * old_z)
        uy = (ay + self._target_pan_y) / (h * old_z)
        new_px = ux * (w * new_z) - ax
        new_py = uy * (h * new_z) - ay
        self._target_zoom = new_z
        self._target_pan_x, self._target_pan_y = self._clamp_pan(new_px, new_py, new_z)

        self.zoom_changed.emit(self._target_zoom)
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def reset_zoom(self) -> None:
        self._target_zoom = 1.0
        self._target_pan_x = 0.0
        self._target_pan_y = 0.0
        self.zoom_changed.emit(1.0)
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _step_zoom_animation(self) -> None:
        dz = self._target_zoom - self._zoom
        dx = self._target_pan_x - self._pan_x
        dy = self._target_pan_y - self._pan_y
        if abs(dz) < 0.004 and abs(dx) < 0.35 and abs(dy) < 0.35:
            self._zoom = self._target_zoom
            self._pan_x = self._target_pan_x
            self._pan_y = self._target_pan_y
            self._anim_timer.stop()
        else:
            ease = 0.32
            self._zoom += dz * ease
            self._pan_x += dx * ease
            self._pan_y += dy * ease
            self._pan_x, self._pan_y = self._clamp_pan(self._pan_x, self._pan_y, self._zoom)
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            delta = event.pixelDelta().y()
        if delta != 0:
            steps = delta / 120.0
            factor = 1.22 ** steps
            self.zoom_toward(factor, event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._recompute()

    def _hit_test(self, pos: QPointF) -> TileBox | None:
        px, py = pos.x(), pos.y()
        for tb in self._layout.tiles:
            vr = self._to_view_rect(tb.rect)
            if vr.x() <= px <= vr.x() + vr.width() and vr.y() <= py <= vr.y() + vr.height():
                return tb
        return None

    def _group_header_at(self, pos: QPointF) -> tuple[AssetCategory, str, QRectF] | None:
        """Return the group whose header band contains ``pos`` in view space."""
        z = self._zoom
        x, y = pos.x(), pos.y()
        for gbox in self._layout.groups:
            hr = gbox.header_rect
            if hr.h <= 0:
                continue
            vx = hr.x * z - self._pan_x
            vy = hr.y * z - self._pan_y
            vw = hr.w * z
            vh = hr.h * z
            if vx <= x <= vx + vw and vy <= y <= vy + vh:
                return gbox.category, gbox.title, QRectF(vx, vy, vw, vh)
        return None

    def _pin_button_rect(self, header: QRectF) -> QRectF:
        """Square pin affordance at the right end of a group header."""
        size = self.PIN_SIZE
        return QRectF(
            header.right() - size - 3.0,
            header.center().y() - size / 2.0,
            size,
            size,
        )

    def _pin_hit_rect(self, header: QRectF) -> QRectF:
        """Click target for the pin: the glyph plus a forgiving margin.

        The visible square is only 13px; without a margin it is fiddly to hit.
        """
        return self._pin_button_rect(header).adjusted(-4.0, -2.0, 3.0, 2.0)

    def set_pinned_groups(self, pinned: dict[AssetCategory, str]) -> None:
        if pinned == self._pinned_groups:
            return
        self._pinned_groups = dict(pinned)
        # Pinning changes whether a header band is reserved, so the geometry
        # must be rebuilt rather than merely repainted.
        if self._items:
            self._recompute()
        self.update()

    def set_watchlist(self, ids: set[str]) -> None:
        """Starred asset ids. Re-renders only when the set actually changes."""
        if ids == self._watchlist:
            return
        self._watchlist = set(ids)
        # Stars are drawn per tile, so the cache has to be rebuilt to refresh
        # them; a plain repaint would keep the stale settled pixmap.
        if self._items:
            self._recompute()
        self.update()

    def set_alert_threshold(self, threshold: float | None) -> None:
        """Ring tiles whose move for the active timeframe exceeds ``threshold``."""
        if threshold == self._alert_threshold:
            return
        self._alert_threshold = threshold
        if self._items:
            self._recompute()
        self.update()

    @property
    def color_mode(self) -> ColorMode:
        return self._color_mode

    def set_color_mode(self, mode: ColorMode) -> None:
        if mode is self._color_mode:
            return
        self._color_mode = mode
        if self._items:
            self._recompute()
        self.update()

    def set_universe(self, items: list[AssetItem]) -> None:
        """Full unfiltered list, used as the sector baseline in relative mode."""
        self._universe = items
        if self._color_mode is ColorMode.RELATIVE_SECTOR and self._items:
            self._recompute()
            self.update()

    def _sector_averages(self) -> dict[tuple[AssetCategory, str], float]:
        """Mean move per (category, group) for the active timeframe.

        Computed from the UNFILTERED universe. Using the visible subset made
        the baseline collapse under filters: with "watchlist only" every starred
        asset became its own one-asset sector, so every tile rendered neutral
        and the mode conveyed nothing. A sector average means "this sector",
        not "the part of it you can currently see".
        """
        tf = self._timeframe
        source = self._universe if self._universe is not None else self._items
        totals: dict[tuple[AssetCategory, str], float] = {}
        counts: dict[tuple[AssetCategory, str], int] = {}
        for item in source:
            pct = item.pct_for(tf)
            # Non-finite values must be excluded, not averaged in: a single inf
            # or nan makes the mean non-finite, which then renders EVERY healthy
            # tile in that sector as unknown grey.
            if pct is None or not math.isfinite(pct):
                continue
            key = (item.category, item.group)
            totals[key] = totals.get(key, 0.0) + pct
            counts[key] = counts.get(key, 0) + 1
        return {k: totals[k] / counts[k] for k in totals if counts.get(k)}

    @staticmethod
    def _relative_pct(
        item: AssetItem,
        pct: float | None,
        averages: dict[tuple[AssetCategory, str], float],
    ) -> float | None:
        """Percentage POINTS away from the sector average, or None if unknown."""
        if pct is None:
            return None
        avg = averages.get((item.category, item.group))
        if avg is None:
            return None
        return pct - avg

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_active and self._drag_last_pos is not None and self._zoom > 1.0:
            delta = event.position() - self._drag_last_pos
            if delta.manhattanLength() > 2.0:
                self._drag_moved = True
            self._drag_last_pos = event.position()
            # Drag panning is direct manipulation: move the rendered position
            # immediately and cancel any easing animation, otherwise the drag
            # fights the zoom tween and the map lags behind the cursor.
            self._anim_timer.stop()
            self._pan_x, self._pan_y = self._clamp_pan(
                self._pan_x - delta.x(),
                self._pan_y - delta.y(),
                self._zoom,
            )
            self._target_pan_x, self._target_pan_y = self._pan_x, self._pan_y
            self._target_zoom = self._zoom
            QToolTip.hideText()
            self._last_hit_pos = None
            self.update()
            event.accept()
            return

        pos = event.position()
        # Skip re-probing if the cursor stayed inside the same pixel: hover
        # state cannot change, and the scan is O(tiles) per event.
        if self._last_hit_pos is not None and pos == self._last_hit_pos:
            super().mouseMoveEvent(event)
            return
        self._last_hit_pos = QPointF(pos)

        # Group-header hover drives the pin affordance. Check this first: the
        # header sits above the tiles and must not be treated as tile hover.
        header = self._group_header_at(pos)
        new_group = (header[0], header[1]) if header is not None else None
        if new_group != self._hovered_group:
            self._hovered_group = new_group
            if new_group is not None:
                self._pin_button = self._pin_button_rect(header[2])
            self.update()
        if new_group is not None:
            over_pin = self._pin_button.contains(pos)
            pinned = self._pinned_groups.get(new_group[0]) == new_group[1]
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            QToolTip.showText(
                event.globalPosition().toPoint(),
                ("Unpin " if pinned else "Pin only ") + f"<b>{new_group[1]}</b>"
                + ("" if pinned else f" in {new_group[0].value}"),
                self,
            )
            if self._hovered_id is not None:
                self._hovered_id = None
            super().mouseMoveEvent(event)
            return
        self.unsetCursor()

        hit = self._hit_test(pos)
        new_id = hit.item.id if hit else None
        if new_id != self._hovered_id:
            self._hovered_id = new_id
            self.update()
            if hit is not None:
                QToolTip.showText(
                    event.globalPosition().toPoint(),
                    self._format_tooltip(hit.item),
                    self,
                )
            else:
                QToolTip.hideText()
        elif hit is not None:
            # Same tile: reposition the existing bubble without rebuilding HTML.
            QToolTip.showText(
                event.globalPosition().toPoint(),
                self._format_tooltip(hit.item),
                self,
            )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_id is not None:
            self._hovered_id = None
        if self._hovered_group is not None:
            self._hovered_group = None
        self.unsetCursor()
        self.update()
        QToolTip.hideText()
        super().leaveEvent(event)

    # Zero click popups/charts; drag pans when zoomed in
    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Reset per press, not only inside the zoom>1 branch: a drag at
            # zoom>1 followed by reset_zoom used to leave this stuck True, which
            # silently disabled double-click-to-open for the rest of the session.
            self._drag_moved = False
            # A click on a group header toggles that group's pin. Headers are
            # above the tiles, so this is checked before drag handling.
            header = self._group_header_at(event.position())
            if header is not None:
                category, title, header_rect = header
                if self._pin_hit_rect(header_rect).contains(event.position()):
                    self.pin_toggled.emit(category, title)
                    event.accept()
                    return
            # Ctrl+click on a tile stars it. Plain click stays inert: the map's
            # only other gesture is double-click, which opens the asset page.
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                hit = self._hit_test(event.position())
                if hit is not None:
                    self.watch_toggled.emit(hit.item)
                    event.accept()
                    return
            if self._zoom > 1.0:
                self._drag_active = True
                self._drag_last_pos = event.position()
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_active:
            self._drag_active = False
            self._drag_last_pos = None
            self.unsetCursor()
            self.update()
        event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Open the asset's Trading Economics page in the system browser.

        Double-click is the only map gesture that leaves the app; single click
        still does nothing, and it is ignored when it lands on a header or
        after a drag so panning never triggers a stray page load.
        """
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        if self._drag_moved or self._group_header_at(event.position()) is not None:
            event.accept()
            return
        hit = self._hit_test(event.position())
        if hit is not None:
            self.asset_activated.emit(hit.item)
        event.accept()

    def _format_tooltip(self, item: AssetItem) -> str:
        if item.category == AssetCategory.BONDS:
            unit = "%" if item.price is not None else ""
            price_lbl = "Yield"
        elif item.category == AssetCategory.CURRENCIES:
            unit = ""
            price_lbl = "Rate"
        elif item.unit and item.price is not None:
            unit = f" {item.unit}"
            price_lbl = "Price"
        else:
            unit = ""
            price_lbl = "Price"
        price_str = format_price(item.price, item.category, item.ticker) + unit
        lines = [
            f"<b>{item.ticker}</b> — {item.name}",
            f"<span style='color:#9aa6bd'>{item.category.value} · {item.group}"
            + (f" / {item.subgroup}" if item.subgroup else "")
            + "</span>",
            f"{price_lbl}: <b>{price_str}</b>",
            f"1D: <b>{format_pct(item.pct_1d)}</b>  |  1W: {format_pct(item.pct_1w)}  |  1M: {format_pct(item.pct_1m)}",
            f"YTD: {format_pct(item.pct_ytd)}  |  YoY: {format_pct(item.pct_yoy)}",
        ]
        if item.market_cap:
            lines.append(f"Market Cap: <b>{format_market_cap(item.market_cap)}</b>")
        if item.dollar_volume:
            lines.append(f"Dollar Vol: <b>{format_market_cap(item.dollar_volume)}</b>")
        if self._session_note and item.category is AssetCategory.STOCKS:
            lines.append(
                f"<span style='color:#f59e0b'>{self._session_note}</span>"
            )
        if item.url:
            lines.append(
                "<span style='color:#6f7a8d'>Double-click to open on Trading Economics</span>"
            )
        return "<br>".join(lines)

    def set_session_note(self, note: str) -> None:
        """Explain frozen stock values in the tooltip; empty string clears it."""
        self._session_note = note

    def show_toast(self, message: str, seconds: int = 2) -> None:
        """Show a short-lived message over the map.

        Used when the status bar is not on screen (fullscreen, narrow window).
        """
        self._toast_text = message
        self._toast_timer.start(seconds * 1000)
        self.update()

    def _clear_toast(self) -> None:
        self._toast_text = ""
        self.update()

    def _paint_toast(self, painter: QPainter, cw: float, ch: float) -> None:
        if not self._toast_text:
            return
        painter.save()
        font = _get_pct_font(max(10, min(14, int(ch / 40))))
        painter.setFont(font)
        fm = QFontMetrics(font)
        box_w = min(cw - 24.0, fm.horizontalAdvance(self._toast_text) + 28.0)
        box_h = fm.height() + 16.0
        box = QRectF((cw - box_w) / 2.0, ch - box_h - 24.0, box_w, box_h)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(16, 20, 28, 235))
        painter.drawRoundedRect(box, 6.0, 6.0)
        painter.setPen(QColor("#e8eef8"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, self._toast_text)
        painter.restore()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.fillRect(self.rect(), _CLR_BG)

        if not self._tile_cache:
            if self._loading:
                self._paint_loading(painter)
            else:
                painter.setPen(_CLR_CAT_TXT)
                painter.setFont(_get_price_font(11))
                painter.drawText(
                    self.rect(),
                    Qt.AlignmentFlag.AlignCenter,
                    self._status_overlay,
                )
            self._paint_toast(painter, float(self.width()), float(self.height()))
            return

        cw = float(self.width())
        ch = float(self.height())
        z = self._zoom
        px = self._pan_x
        py = self._pan_y
        interacting = self._anim_timer.isActive() or self._drag_active
        if interacting:
             # Fast vector render for active zoom/pan (no blurs, minimal text shaping)
             self._paint_vector(painter, cw, ch, z, px, py, interacting=True)
             self._paint_pin_accordances(painter, cw, ch)
             self._paint_toast(painter, cw, ch)
             return

        # Settled state: reuse exact viewport QPixmap
        key = (
            int(round(z * 1000)),
            int(round(px * 10)),
            int(round(py * 10)),
            int(cw),
            int(ch),
            self._layout_version,
        )
        if self._settled_pixmap is None or self._settled_key != key:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            pm = QPixmap(max(1, int(round(cw * dpr))), max(1, int(round(ch * dpr))))
            pm.setDevicePixelRatio(dpr)
            pm.fill(_CLR_BG)
            vp = QPainter(pm)
            self._paint_vector(vp, cw, ch, z, px, py, interacting=False)
            vp.end()
            self._settled_pixmap = pm
            self._settled_key = key
            self._settled_zoom = z
            self._settled_pan_x = px
            self._settled_pan_y = py
            self._settled_version = self._layout_version

        painter.drawPixmap(0, 0, self._settled_pixmap)

        self._paint_pin_accordances(painter, cw, ch)
        # Drawn over the cached pixmap, never into it: the toast is transient,
        # so baking it into the settled cache would make it outlive its timer.
        self._paint_toast(painter, cw, ch)

        if self._hovered_id is not None:
            for tb, _, _, _ in self._tile_cache:
                if tb.item.id == self._hovered_id:
                    r = tb.rect
                    hr = QRectF(r.x * z - px, r.y * z - py, r.w * z, r.h * z)
                    painter.setPen(_PEN_HOVER)
                    painter.drawRect(
                        QRectF(
                            hr.x() + 0.5,
                            hr.y() + 0.5,
                            max(0.0, hr.width() - 1.0),
                            max(0.0, hr.height() - 1.0),
                        )
                    )
                    break



    def _paint_pin_accordances(
        self, painter: QPainter, cw: float, ch: float
    ) -> None:
        """Draw sector-header pin buttons.

        Kept out of _paint_vector because that output is cached in the settled
        pixmap, and hover state is not part of the cache key — a pin drawn there
        would never appear until the map relaid out. Drawn live, like the tile
        hover ring.
        """
        if not self._layout.groups:
            return
        z = self._zoom
        px = self._pan_x
        py = self._pan_y
        painter.save()
        for gbox in self._layout.groups:
            hr = gbox.header_rect
            if hr.h <= 0:
                continue
            hx = hr.x * z - px
            hy = hr.y * z - py
            hw = hr.w * z
            hh = hr.h * z
            if hx + hw < 0 or hx > cw or hy + hh < 0 or hy > ch:
                continue

            is_pinned = self._pinned_groups.get(gbox.category) == gbox.title
            hovered = self._hovered_group == (gbox.category, gbox.title)
            if hh < 11 or not (hovered or is_pinned):
                continue

            btn = self._pin_button_rect(QRectF(hx, hy, hw, hh))
            if btn.width() < 5:
                continue

            painter.setPen(Qt.PenStyle.NoPen)
            if is_pinned:
                painter.setBrush(QColor("#4d94f0"))
            else:
                painter.setBrush(QColor(255, 255, 255, 46))
            painter.drawRoundedRect(btn, 2.0, 2.0)

            painter.setPen(QColor("#ffffff") if is_pinned else QColor("#dbe4f0"))
            glyph_pt = max(7, min(10, int(btn.height() * 0.8)))
            painter.setFont(_get_ticker_font(glyph_pt)[0])
            painter.drawText(
                btn, Qt.AlignmentFlag.AlignCenter, "\u2715" if is_pinned else "+"
            )
        painter.restore()

    def _paint_vector(
        self,
        painter: QPainter,
        cw: float,
        ch: float,
        z: float,
        px: float,
        py: float,
        interacting: bool,
    ) -> None:
        # 1. Category containers & headers
        cat_pt = max(8, min(12, int(7 * z)))
        # Copy: _get_*_font returns shared cached instances, and letter spacing
        # must apply to headers only.
        cat_font = QFont(_get_pct_font(cat_pt))
        cat_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.0)
        cat_fm = QFontMetrics(cat_font)
        for cbox in self._layout.categories:
            cr = cbox.rect
            cx = cr.x * z - px
            cy = cr.y * z - py
            c_w = cr.w * z
            c_h = cr.h * z
            if cx + c_w < 0 or cx > cw or cy + c_h < 0 or cy > ch:
                continue
            painter.fillRect(QRectF(cx, cy, c_w, c_h), _CLR_CAT_BG)
            hr = cbox.header_rect
            if hr.h > 0:
                hrect = QRectF(hr.x * z - px, hr.y * z - py, hr.w * z, hr.h * z)
                painter.fillRect(hrect, _CLR_CAT_HDR)
                painter.setFont(cat_font)
                painter.setPen(_CLR_CAT_TXT)
                txt = cbox.category.value.upper()
                if not interacting:
                    txt = cat_fm.elidedText(txt, Qt.TextElideMode.ElideRight, max(10, int(hrect.width() - 8)))
                painter.drawText(
                    hrect.adjusted(6, 0, -4, 0),
                    Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                    txt,
                )

        # 2. Sector/Region group headers
        grp_pt = max(8, min(11, int(7 * z)))
        grp_font = QFont(_get_pct_font(grp_pt))
        grp_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
        grp_fm = QFontMetrics(grp_font)
        for gbox in self._layout.groups:
            hr = gbox.header_rect
            if hr.h <= 0:
                continue
            hx = hr.x * z - px
            hy = hr.y * z - py
            hw = hr.w * z
            hh = hr.h * z
            if hx + hw < 0 or hx > cw or hy + hh < 0 or hy > ch:
                continue
            hrect = QRectF(hx, hy, hw, hh)
            painter.fillRect(hrect, _CLR_GRP_HDR)
            painter.setFont(grp_font)
            painter.setPen(_CLR_GRP_TXT)
            txt = gbox.title.upper()
            if not interacting:
                txt = grp_fm.elidedText(txt, Qt.TextElideMode.ElideRight, max(8, int(hw - 6)))
            painter.drawText(
                hrect.adjusted(4, 0, -3, 0),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                txt,
            )

        # 3. Asset tiles
        align_center = Qt.AlignmentFlag.AlignCenter
        for tb, fill_color, pct_txt, price_txt in self._tile_cache:
            r = tb.rect
            tw = r.w * z
            th = r.h * z
            if tw < 1.0 or th < 1.0:
                continue
            tx = r.x * z - px
            ty = r.y * z - py
            if tx + tw < 0 or tx > cw or ty + th < 0 or ty > ch:
                continue

            qrect = QRectF(tx, ty, tw, th)
            painter.fillRect(qrect, fill_color)
            painter.setPen(_PEN_BORDER)
            painter.drawRect(qrect)

            # Watchlist star. Suppressed on tiny tiles, where a glyph would be
            # noise rather than information.
            if tb.item.id in self._watchlist and tw >= 16 and th >= 13:
                star_pt = max(7, min(12, int(min(tw, th) * 0.22)))
                painter.setFont(_get_ticker_font(star_pt)[0])
                painter.setPen(_CLR_STAR)
                painter.drawText(
                    QRectF(tx + 1.5, ty + 0.5, star_pt * 1.7, star_pt * 1.7),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                    "\u2605",
                )

            # Alert ring: an inset outline for moves beyond the threshold.
            if tb.item.id in self._alert_ids and tw >= 6 and th >= 6:
                painter.save()
                painter.setPen(_PEN_ALERT)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                inset = 1.5
                painter.drawRect(
                    QRectF(
                        tx + inset,
                        ty + inset,
                        max(0.0, tw - inset * 2),
                        max(0.0, th - inset * 2),
                    )
                )
                painter.restore()

            if tw >= 24 and th >= 14:
                self._draw_tile_text_fast(
                    painter,
                    tb.item.ticker,
                    qrect,
                    pct_txt,
                    price_txt,
                    interacting,
                    align_center,
                )

    def _draw_tile_text_fast(
        self,
        painter: QPainter,
        ticker: str,
        qrect: QRectF,
        pct_txt: str,
        price_txt: str,
        interacting: bool,
        align_center: Qt.AlignmentFlag,
    ) -> None:
        w = qrect.width()
        h = qrect.height()

        # Decide which rows to show first, then size the ticker so the chosen
        # rows actually fit. Deriving the font from tile size alone (the old
        # behaviour) let ticker, percentage and price collide in short tiles.
        show_pct = w >= 40 and h >= 26
        show_price = show_pct and w >= 86 and h >= 54 and bool(price_txt)
        rows = 3 if show_price else (2 if show_pct else 1)

        pad = 2.0
        avail_h = max(1.0, h - 2.0)
        # Reserve a little vertical breathing room between rows.
        slot_h = avail_h / rows
        base_pt = int(min(w / 4.6, slot_h / 1.35))
        base_pt = max(7, min(30, base_pt))

        # During zoom/pan, blit a cached raster of the whole label block instead
        # of shaping text every frame. Buckets keep the cache warm while
        # dragging, at the cost of imperceptible size quantisation mid-motion;
        # the settled render below is always drawn live and stays crisp.
        if interacting:
            self._blit_cached_label(painter, ticker, qrect, pct_txt, price_txt)
            return

        ticker_font, ticker_txt = _fit_ticker_font(ticker, base_pt, max(4.0, w - 6.0))

        if not show_pct:
            r = qrect.adjusted(2, 1, -2, -1)
            painter.setFont(ticker_font)
            painter.setPen(_CLR_SHADOW)
            painter.drawText(r.translated(1.0, 1.0), align_center, ticker_txt)
            painter.setPen(_CLR_WHITE)
            painter.drawText(r, align_center, ticker_txt)
            return

        # The percentage is the second-most important element, so it keeps a
        # healthy share of the ticker's size without outgrowing a shrunk ticker.
        eff_pt = min(base_pt, ticker_font.pointSize())
        pct_pt = max(7, min(20, int(eff_pt * 0.80)))
        pct_font = _get_pct_font(pct_pt)
        x_l = qrect.left() + pad
        inner_w = w - 2 * pad

        if show_price:
            price_font = _get_price_font(max(6, min(12, int(eff_pt * 0.48))))
            # Weight the ticker largest, then the move, then the reference price.
            t_h = avail_h * 0.38
            p_h = avail_h * 0.34
            pr_h = avail_h * 0.28
            top_y = qrect.top() + 1.0
            r1 = QRectF(x_l, top_y, inner_w, t_h)
            r2 = QRectF(x_l, top_y + t_h, inner_w, p_h)
            r3 = QRectF(x_l, top_y + t_h + p_h, inner_w, pr_h)

            painter.setFont(ticker_font)
            painter.setPen(_CLR_SHADOW)
            painter.drawText(r1.translated(1.0, 1.0), align_center, ticker_txt)
            painter.setPen(_CLR_WHITE)
            painter.drawText(r1, align_center, ticker_txt)

            painter.setFont(pct_font)
            painter.setPen(_CLR_SHADOW)
            painter.drawText(r2.translated(1.0, 1.0), align_center, pct_txt)
            painter.setPen(_CLR_PCT_TXT)
            painter.drawText(r2, align_center, pct_txt)

            painter.setFont(price_font)
            painter.setPen(_CLR_PRICE_TXT)
            painter.drawText(r3, align_center, price_txt)
        else:
            t_h = avail_h * 0.52
            p_h = avail_h * 0.48
            top_y = qrect.top() + 1.0
            r1 = QRectF(x_l, top_y, inner_w, t_h)
            r2 = QRectF(x_l, top_y + t_h, inner_w, p_h)

            painter.setFont(ticker_font)
            painter.setPen(_CLR_SHADOW)
            painter.drawText(r1.translated(1.0, 1.0), align_center, ticker_txt)
            painter.setPen(_CLR_WHITE)
            painter.drawText(r1, align_center, ticker_txt)

            painter.setFont(pct_font)
            painter.setPen(_CLR_SHADOW)
            painter.drawText(r2.translated(1.0, 1.0), align_center, pct_txt)
            painter.setPen(_CLR_PCT_TXT)
            painter.drawText(r2, align_center, pct_txt)

    def _blit_cached_label(
        self,
        painter: QPainter,
        ticker: str,
        qrect: QRectF,
        pct_txt: str,
        price_txt: str,
    ) -> None:
        """Draw a tile's label, scaled continuously with the tile.

        The raster is cached at a quantised size (cheap to reuse while zooming),
        but it is *drawn* into the tile's exact rect. Drawing at the bucket size
        instead made the text freeze for a few frames and then jump 8px, which
        read as vibration. Scaling a slightly differently-sized raster is
        invisible; snapping is not.
        """
        w = qrect.width()
        h = qrect.height()
        if w < 8 or h < 6:
            return
        # 8px buckets. Since the raster is now scaled to the tile's live rect,
        # the bucket only sets the *source* resolution — the drawn size still
        # tracks the tile exactly, so a coarse bucket no longer causes snapping.
        # Measured at 600 tiles: 16px is marginally faster than 8px for zoom
        # frames, but scales further away from native, softening text mid-zoom.
        bw = int(w) & ~7
        bh = int(h) & ~7
        if bw < 8 or bh < 6:
            bw, bh = max(8, int(w)), max(6, int(h))
        # Cap raster dimensions so deep 8-10x zoom on a single large tile scales
        # a crisp bounded texture instead of allocating 4000x3000px bitmaps.
        if bw > 512 or bh > 320:
            scale_down = min(512.0 / bw, 320.0 / bh)
            bw = max(8, int(bw * scale_down) & ~7)
            bh = max(8, int(bh * scale_down) & ~7)
        # Text is part of the key: a price tick while zooming must not keep
        # painting the previous value from the cache.
        key = (ticker, bw, bh, pct_txt, price_txt)
        pm = self._label_cache.get(key)
        if pm is None:
            if len(self._label_cache) > 512:
                self._label_cache.clear()
            pm = self._render_label(ticker, bw, bh, pct_txt, price_txt)
            self._label_cache[key] = pm

        dpr = max(1.0, float(pm.devicePixelRatio()))
        src_w = pm.width() / dpr
        src_h = pm.height() / dpr
        # Scaling a raster costs more than blitting it 1:1. Most frames the
        # bucket is within a couple of pixels of the live size, so only pay for
        # the smooth transform when the difference would actually be visible.
        if abs(src_w - w) <= 1.0 and abs(src_h - h) <= 1.0:
            painter.drawPixmap(int(qrect.left()), int(qrect.top()), pm)
            return

        # Qt6 drawPixmap(target, pixmap, source) expects source in device pixels.
        source = QRectF(0.0, 0.0, float(pm.width()), float(pm.height()))
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(qrect, pm, source)

    def _render_label(
        self, ticker: str, w: int, h: int, pct_txt: str, price_txt: str
    ) -> QPixmap:
        """Rasterise one tile label block at a fixed integer size."""
        dpr = max(1.0, float(self.devicePixelRatioF()))
        pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        qrect = QRectF(0, 0, float(w), float(h))
        align_center = Qt.AlignmentFlag.AlignCenter

        show_pct = w >= 40 and h >= 26
        show_price = show_pct and w >= 86 and h >= 54 and bool(price_txt)
        rows = 3 if show_price else (2 if show_pct else 1)
        avail_h = max(1.0, h - 2.0)
        slot_h = avail_h / rows
        base_pt = max(7, min(30, int(min(w / 4.6, slot_h / 1.35))))
        ticker_font, ticker_txt = _fit_ticker_font(ticker, base_pt, max(4.0, w - 6.0))

        if not show_pct:
            r = qrect.adjusted(2, 1, -2, -1)
            p.setFont(ticker_font)
            p.setPen(_CLR_SHADOW)
            p.drawText(r.translated(1.0, 1.0), align_center, ticker_txt)
            p.setPen(_CLR_WHITE)
            p.drawText(r, align_center, ticker_txt)
            p.end()
            return pm

        eff_pt = min(base_pt, ticker_font.pointSize())
        pct_font = _get_pct_font(max(7, min(20, int(eff_pt * 0.80))))
        x_l, inner_w = 2.0, w - 4.0
        if show_price:
            price_font = _get_price_font(max(6, min(12, int(eff_pt * 0.48))))
            t_h, p_h = avail_h * 0.38, avail_h * 0.34
            r1 = QRectF(x_l, 1.0, inner_w, t_h)
            r2 = QRectF(x_l, 1.0 + t_h, inner_w, p_h)
            r3 = QRectF(x_l, 1.0 + t_h + p_h, inner_w, avail_h * 0.28)
            p.setFont(ticker_font)
            p.setPen(_CLR_WHITE)
            p.drawText(r1, align_center, ticker_txt)
            p.setFont(pct_font)
            p.setPen(_CLR_PCT_TXT)
            p.drawText(r2, align_center, pct_txt)
            p.setFont(price_font)
            p.setPen(_CLR_PRICE_TXT)
            p.drawText(r3, align_center, price_txt)
        else:
            t_h = avail_h * 0.52
            r1 = QRectF(x_l, 1.0, inner_w, t_h)
            r2 = QRectF(x_l, 1.0 + t_h, inner_w, avail_h * 0.48)
            p.setFont(ticker_font)
            p.setPen(_CLR_WHITE)
            p.drawText(r1, align_center, ticker_txt)
            p.setFont(pct_font)
            p.setPen(_CLR_PCT_TXT)
            p.drawText(r2, align_center, pct_txt)
        p.end()
        return pm


_SETTINGS_ORG = "obscura-market-scanner"
_SETTINGS_APP = "MainWindow"


def _settings_bool(raw: object) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
    return None


def _settings_float(raw: object) -> float | None:
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, str):
        try:
            return float(raw)
        except ValueError:
            return None
    return None


class MainWindow(QMainWindow):
    _DOT_STYLES = {
        "live": "color: #30cc5a; font-size: 8px; background: transparent;",
        "stale": "color: #f59e0b; font-size: 8px; background: transparent;",
        "error": "color: #f63538; font-size: 8px; background: transparent;",
        "off": "color: #6b7280; font-size: 8px; background: transparent;",
    }
    _DOT_TOOLTIPS = {
        "live": "Live Socket.IO feed",
        "stale": "Feed quiet or cooling down",
        "error": "Feed error or rate-limited",
        "off": "Category disabled",
    }

    def __init__(
        self,
        obscura_bin: str = "obscura",
        poll_interval: float | None = None,
        refresh_minutes: float = 45.0,
        recycle_hours: float = 6.0,
        start_worker: bool = True,
        settings: QSettings | None = None,
        verbose: bool = False,
        session_clock: SessionClock | None = None,
    ) -> None:
        super().__init__()
        self.setWindowTitle("Obscura Market Scanner — Trading Economics")
        # Frameless: the app's own glass topbar doubles as the title bar, with
        # quiet – □ × glyphs at its right edge. Saves the native title strip.
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            self.resize(min(1600, max(1100, int(avail.width() * 0.84))), min(980, max(680, int(avail.height() * 0.84))))
        else:
            self.resize(1440, 860)
        self.setMinimumSize(280, 200)
        self.setMaximumSize(16777215, 16777215)
        self.setStyleSheet(_build_stylesheet())
        # Frameless windows get no OS edge resizing; track it ourselves.
        self.setMouseTracking(True)
        self._resize_edge: Qt.Edge | None = None
        self._resize_start_geo: QRect | None = None
        self._resize_start_pos: QPoint | None = None
        self._drag_offset: QPoint | None = None

        self._settings = (
            settings if settings is not None else QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        )

        # Poll interval precedence: explicit argument wins, then last saved, then 5.0
        resolved_interval = poll_interval
        if resolved_interval is None:
            stored = _settings_float(self._settings.value("v1/poll_interval"))
            resolved_interval = stored if stored is not None else 5.0
        resolved_interval = max(5.0, float(resolved_interval))
        self._current_poll_interval = resolved_interval

        self._all_items: list[AssetItem] = []
        self._dollar_volumes: dict[str, float] = {}
        self._filter_state = FilterState()
        self._mover_tickers: dict[str, list[str]] = {"gain": [], "lose": []}
        self._fx_ranking: list[tuple[str, float]] = []
        self._fx_has_data: bool = False
        self._group_checkboxes: dict[str, QPushButton] = {}
        self._group_name_labels: dict[str, QLabel] = {}
        self._group_count_labels: dict[str, QLabel] = {}
        self._group_pin_buttons: dict[str, QPushButton] = {}
        self._last_update_str = "—"
        self._sidebar_pinned = True
        # Remembered so repeat screenshots open where the last one was saved.
        self._screenshot_dir: str = ""
        self._drawer_open = False
        self._drawer_target_open = False
        self._session_freezer = SessionFreezer(session_clock or DEFAULT_CLOCK)
        self._session_state: SessionState | None = None

        self._build_ui(resolved_interval)
        restored_categories = self._restore_ui_state()
        # Restored pins must reach the canvas before the first snapshot, so the
        # very first render already matches the saved view.
        self.canvas.set_pinned_groups(self._filter_state.pinned_groups)
        self.canvas.set_watchlist(self._filter_state.watchlist)
        if self._filter_state.alert_threshold is not None:
            self.canvas.set_alert_threshold(self._filter_state.alert_threshold)
        self.canvas.set_color_mode(self._filter_state.color_mode)

        self._worker: ScannerWorker | None = None
        self._vol_worker: VolumeWorker | None = None
        if start_worker:
            self._worker = ScannerWorker(
                obscura_bin=obscura_bin,
                poll_interval=self._current_poll_interval,
                refresh_minutes=refresh_minutes,
                recycle_hours=recycle_hours,
            )
            self._worker.snapshot_ready.connect(self._on_snapshot)
            self._worker.status_changed.connect(self._on_status)
            self._worker.category_health_ready.connect(self._on_category_health)
            self._worker.startup_progress.connect(self._on_startup_progress)
            if verbose:
                self._worker.status_changed.connect(self._verbose_status)
                self._worker.snapshot_ready.connect(self._verbose_snapshot)
            if restored_categories is not None:
                self._worker.set_enabled_categories(restored_categories)
            self._worker.start()

            self._vol_worker = VolumeWorker(refresh_seconds=120.0)
            self._vol_worker.volumes_ready.connect(self._on_volumes_ready)
            self._vol_worker.start()

    def _build_ui(self, poll_interval: float) -> None:
        root = QFrame()
        root.setObjectName("root")
        root.setMouseTracking(True)
        root.installEventFilter(self)
        self.setCentralWidget(root)

        # Full-bleed Finviz layout: elevated full-height sidebar on the left,
        # seamless graphite map column (topbar + canvas + bottombar) on the right.
        outer = QHBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._outer_layout = outer
        self._center_area = root
        self._center_layout = outer

        # Slim left strip visible only when sidebar is collapsed (hovering peeks)
        self.collapsed_rail = QFrame(root)
        self.collapsed_rail.setObjectName("collapsedRail")
        self.collapsed_rail.setFixedWidth(26)
        self.collapsed_rail.setMouseTracking(True)
        rail_layout = QVBoxLayout(self.collapsed_rail)
        rail_layout.setContentsMargins(2, 8, 2, 8)
        rail_layout.setSpacing(0)

        self.rail_dock_btn = QPushButton()
        self.rail_dock_btn.setObjectName("dockBtn")
        self.rail_dock_btn.setIcon(_make_svg_icon(SVG_SIDEBAR_PANEL, color="#9aa1b0", size=14))
        self.rail_dock_btn.setIconSize(QSize(14, 14))
        self.rail_dock_btn.setFixedSize(22, 24)
        self.rail_dock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.rail_dock_btn.setToolTip("Pin sidebar open (hover rail to peek)")
        self.rail_dock_btn.clicked.connect(lambda: self._set_sidebar_pinned(True))
        rail_layout.addWidget(self.rail_dock_btn, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        rail_layout.addStretch(1)
        self.collapsed_rail.hide()
        outer.addWidget(self.collapsed_rail)

        # Full-height Finviz-style sidebar (#22262f) with single scrollable body
        # and a permanently pinned bottom timeframe footer.
        self._sidebar_width = 248
        self.sidebar = QFrame(root)
        self.sidebar.setObjectName("sidebar")
        self.sidebar.setFixedWidth(self._sidebar_width)
        self.sidebar.setMouseTracking(True)

        self.sb_scroll = QScrollArea()
        self.sb_scroll.setObjectName("sidebarScroll")
        self.sb_scroll.setWidgetResizable(True)
        self.sb_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sb_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.sb_scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.sb_scroll.viewport().setMouseTracking(True)

        sb_inner = QWidget()
        sb_inner.setObjectName("sidebarInner")
        sb_inner.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        sb_layout = QVBoxLayout(sb_inner)
        sb_layout.setContentsMargins(10, 8, 10, 10)
        sb_layout.setSpacing(7)
        self.sb_scroll.setWidget(sb_inner)

        sb_outer = QVBoxLayout(self.sidebar)
        sb_outer.setContentsMargins(0, 0, 0, 0)
        sb_outer.setSpacing(0)
        sb_outer.addWidget(self.sb_scroll, 1)

        # ---- 1. VIEW AS (Finviz recessed well) ------------------------------
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(2, 0, 0, 0)
        view_hdr = QLabel("VIEW AS")
        view_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        hdr_row.addWidget(view_hdr)
        hdr_row.addStretch(1)

        self.sidebar_btn = QPushButton()
        self.sidebar_btn.setObjectName("dockBtn")
        self.sidebar_btn.setIcon(_make_svg_icon(SVG_SIDEBAR_PANEL, color="#9aa1b0", size=14))
        self.sidebar_btn.setIconSize(QSize(14, 14))
        self.sidebar_btn.setCheckable(True)
        self.sidebar_btn.setChecked(True)
        self.sidebar_btn.setFixedSize(24, 24)
        self.sidebar_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sidebar_btn.setToolTip("Collapse / Pin sidebar")
        self.sidebar_btn.toggled.connect(self._toggle_sidebar)
        hdr_row.addWidget(self.sidebar_btn)
        sb_layout.addLayout(hdr_row)

        view_card = QFrame()
        view_card.setObjectName("viewAsCard")
        vc_layout = QVBoxLayout(view_card)
        vc_layout.setContentsMargins(4, 4, 6, 4)
        vc_layout.setSpacing(2)

        self.category_checks: dict[AssetCategory, QPushButton] = {}
        self._category_dots: dict[AssetCategory, QLabel] = {}
        self._category_dot_state: dict[AssetCategory, str] = {}
        for cat in AssetCategory:
            row = QWidget()
            row_l = QHBoxLayout(row)
            row_l.setContentsMargins(0, 0, 0, 0)
            row_l.setSpacing(4)
            btn = QPushButton(f"  {cat.value}")
            btn.setObjectName("viewAsBtn")
            btn.setIcon(_make_svg_icon(CATEGORY_SVGS[cat], color="#c2c8d4", size=13))
            btn.setIconSize(QSize(13, 13))
            btn.setCheckable(True)
            btn.setChecked(True)
            btn.setFixedHeight(28)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.toggled.connect(self._on_category_toggled)
            self.category_checks[cat] = btn
            row_l.addWidget(btn, 1)

            dot = QLabel("●")
            dot.setStyleSheet(self._DOT_STYLES["off"])
            dot.setToolTip(self._DOT_TOOLTIPS["off"])
            row_l.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            self._category_dots[cat] = dot
            self._category_dot_state[cat] = "off"
            vc_layout.addWidget(row)
        sb_layout.addWidget(view_card)

        # ---- 2. SIZE BY (Finviz rhythm right below VIEW AS) -----------------
        size_hdr = QLabel("SIZE BY")
        size_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px; margin-top: 4px;"
        )
        sb_layout.addWidget(size_hdr)

        size_row = QHBoxLayout()
        size_row.setSpacing(6)
        self.size_cap_btn = QPushButton(" Market")
        self.size_cap_btn.setObjectName("sizePillBtn")
        self.size_cap_btn.setIcon(_make_svg_icon(SVG_TREEMAP, color="#d0d5df", size=13))
        self.size_cap_btn.setIconSize(QSize(13, 13))
        self.size_cap_btn.setCheckable(True)
        self.size_cap_btn.setChecked(True)
        self.size_cap_btn.setFixedHeight(30)
        self.size_cap_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size_cap_btn.setToolTip("Size boxes by Market Cap")

        self.size_eq_btn = QPushButton(" Equal")
        self.size_eq_btn.setObjectName("sizePillBtn")
        self.size_eq_btn.setIcon(_make_svg_icon(SVG_EQUAL_GLOBE, color="#d0d5df", size=13))
        self.size_eq_btn.setIconSize(QSize(13, 13))
        self.size_eq_btn.setCheckable(True)
        self.size_eq_btn.setFixedHeight(30)
        self.size_eq_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size_eq_btn.setToolTip("Equal box sizes")

        self.size_cap_btn.clicked.connect(lambda: self._set_size_mode(SizeMode.MARKET_CAP))
        self.size_eq_btn.clicked.connect(lambda: self._set_size_mode(SizeMode.EQUAL))
        size_row.addWidget(self.size_cap_btn, 1)
        size_row.addWidget(self.size_eq_btn, 1)
        sb_layout.addLayout(size_row)

        self.size_dv_btn = QPushButton(" Dollar Volume")
        self.size_dv_btn.setObjectName("dollarVolBtn")
        self.size_dv_btn.setIcon(_make_svg_icon(SVG_DOLLAR, color="#dce0e8", size=13))
        self.size_dv_btn.setIconSize(QSize(13, 13))
        self.size_dv_btn.setCheckable(True)
        self.size_dv_btn.setChecked(False)
        self.size_dv_btn.setFixedHeight(30)
        self.size_dv_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.size_dv_btn.setToolTip("Size boxes by daily Dollar Volume (Price × Shares Traded)")
        self.size_dv_btn.clicked.connect(lambda: self._set_size_mode(SizeMode.DOLLAR_VOLUME))
        sb_layout.addWidget(self.size_dv_btn)

        # ---- 3. MAP FILTER (Finviz airy sector list — no nested scroll) -----
        grp_hdr_row = QHBoxLayout()
        grp_hdr_row.setContentsMargins(0, 6, 0, 0)
        grp_hdr = QLabel("MAP FILTER")
        grp_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        grp_hdr_row.addWidget(grp_hdr)
        grp_hdr_row.addStretch(1)
        all_btn = QPushButton("All")
        all_btn.setObjectName("linkBtn")
        all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        all_btn.clicked.connect(lambda: self._set_all_groups(True))
        none_btn = QPushButton("None")
        none_btn.setObjectName("linkBtn")
        none_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        none_btn.clicked.connect(lambda: self._set_all_groups(False))
        grp_hdr_row.addWidget(all_btn)
        grp_hdr_row.addWidget(none_btn)
        sb_layout.addLayout(grp_hdr_row)

        self._groups_container = QWidget()
        self._groups_container.setObjectName("groupsContainer")
        self._groups_layout = QVBoxLayout(self._groups_container)
        self._groups_layout.setContentsMargins(0, 0, 0, 0)
        self._groups_layout.setSpacing(1)
        self._groups_layout.addStretch(1)
        sb_layout.addWidget(self._groups_container)

        # Subtle divider between core Finviz navigation and screening tools
        sb_div = QFrame()
        sb_div.setObjectName("sidebarDivider")
        sb_div.setFixedHeight(1)
        sb_layout.addSpacing(4)
        sb_layout.addWidget(sb_div)
        sb_layout.addSpacing(2)

        # ---- 4. COLOR BY ----------------------------------------------------
        color_hdr = QLabel("COLOR BY")
        color_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        sb_layout.addWidget(color_hdr)

        color_row = QHBoxLayout()
        color_row.setSpacing(6)
        self.color_pct_btn = QPushButton("Percent")
        self.color_pct_btn.setObjectName("sizePillBtn")
        self.color_pct_btn.setCheckable(True)
        self.color_pct_btn.setChecked(True)
        self.color_pct_btn.setFixedHeight(29)
        self.color_pct_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_pct_btn.setToolTip("Colour by the asset's own move")
        self.color_sector_btn = QPushButton("Vs Sector")
        self.color_sector_btn.setObjectName("sizePillBtn")
        self.color_sector_btn.setCheckable(True)
        self.color_sector_btn.setFixedHeight(29)
        self.color_sector_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.color_sector_btn.setToolTip(
            "Colour by move versus the sector average (tiles still show the real move)"
        )
        self.color_pct_btn.clicked.connect(lambda: self._set_color_mode(ColorMode.PERCENT))
        self.color_sector_btn.clicked.connect(
            lambda: self._set_color_mode(ColorMode.RELATIVE_SECTOR)
        )
        color_row.addWidget(self.color_pct_btn, 1)
        color_row.addWidget(self.color_sector_btn, 1)
        sb_layout.addLayout(color_row)

        # ---- 5. WATCHLIST ---------------------------------------------------
        watch_hdr = QLabel("WATCHLIST")
        watch_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px; margin-top: 3px;"
        )
        sb_layout.addWidget(watch_hdr)

        self.watch_only_btn = QPushButton(" Watchlist only")
        self.watch_only_btn.setObjectName("dollarVolBtn")
        self.watch_only_btn.setIcon(_make_svg_icon(SVG_STAR, color="#d0d5df", size=13))
        self.watch_only_btn.setIconSize(QSize(13, 13))
        self.watch_only_btn.setCheckable(True)
        self.watch_only_btn.setChecked(False)
        self.watch_only_btn.setFixedHeight(29)
        self.watch_only_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.watch_only_btn.setToolTip("Show only starred assets (Ctrl+click a tile to star)")
        self.watch_only_btn.toggled.connect(self._on_watch_only_toggled)
        sb_layout.addWidget(self.watch_only_btn)

        # ---- 6. ALERTS ------------------------------------------------------
        alert_hdr_row = QHBoxLayout()
        alert_hdr_row.setContentsMargins(0, 3, 0, 0)
        alert_hdr = QLabel("ALERTS")
        alert_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px;"
        )
        alert_hdr_row.addWidget(alert_hdr)
        alert_hdr_row.addStretch(1)
        self.alert_off_btn = QPushButton("Off")
        self.alert_off_btn.setObjectName("linkBtn")
        self.alert_off_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.alert_off_btn.setToolTip("Turn alerts off")
        self.alert_off_btn.clicked.connect(lambda: self._set_alert_threshold(None))
        alert_hdr_row.addWidget(self.alert_off_btn)
        sb_layout.addLayout(alert_hdr_row)

        alert_row = QHBoxLayout()
        alert_row.setSpacing(5)
        self._alert_buttons: dict[float, QPushButton] = {}
        for pct in (1.0, 2.0, 3.0, 5.0):
            b = QPushButton(f"±{int(pct)}%")
            b.setObjectName("sizePillBtn")
            b.setCheckable(True)
            b.setFixedHeight(27)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Ring tiles moving more than {int(pct)}% at the active timeframe")
            b.clicked.connect(lambda _=False, p=pct: self._set_alert_threshold(p))
            alert_row.addWidget(b, 1)
            self._alert_buttons[pct] = b
        sb_layout.addLayout(alert_row)

        # ---- 7. TOP MOVERS (color-coded gainers / losers) -------------------
        movers_hdr = QLabel("TOP MOVERS")
        movers_hdr.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.8px; margin-top: 4px;"
        )
        sb_layout.addWidget(movers_hdr)

        self._movers_rows: dict[str, list[QPushButton]] = {"gain": [], "lose": []}
        movers_cols = QHBoxLayout()
        movers_cols.setSpacing(6)
        for kind, glyph, hdr_color in (
            ("gain", "▲ Gainers", "#42c967"),
            ("lose", "▼ Losers", "#e8585c"),
        ):
            col = QVBoxLayout()
            col.setSpacing(1)
            col_lbl = QLabel(glyph)
            col_lbl.setStyleSheet(
                f"color: {hdr_color}; font-size: 9px; font-weight: 600; padding-left: 4px;"
            )
            col.addWidget(col_lbl)
            for i in range(5):
                b = QPushButton("—")
                b.setObjectName("moverBtn")
                b.setProperty("kind", kind)
                b.setFixedHeight(20)
                b.setMinimumWidth(0)
                b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.setVisible(False)
                b.clicked.connect(
                    lambda _=False, kind=kind, idx=i: self._on_mover_clicked(kind, idx)
                )
                col.addWidget(b)
                self._movers_rows[kind].append(b)
            movers_cols.addLayout(col, 1)
        sb_layout.addLayout(movers_cols)
        sb_layout.addStretch(1)

        # ---- Pinned Sidebar Footer: Timeframe selector (always reachable) ---
        sb_footer = QFrame(self.sidebar)
        sb_footer.setObjectName("sidebarFooter")
        sb_footer.setMouseTracking(True)
        self._sb_footer = sb_footer
        sf_layout = QVBoxLayout(sb_footer)
        sf_layout.setContentsMargins(10, 8, 10, 10)
        sf_layout.setSpacing(0)

        self.tf_combo = _ChevronComboBox()
        self.tf_combo.setObjectName("finvizSelect")
        tf_labels = {
            Timeframe.D1: "1-Day Performance",
            Timeframe.W1: "1-Week Performance",
            Timeframe.M1: "1-Month Performance",
            Timeframe.YTD: "YTD Performance",
            Timeframe.YOY: "YoY Performance",
        }
        for tf in Timeframe:
            self.tf_combo.addItem(tf_labels[tf], tf.value)
        self.tf_combo.setFixedHeight(32)
        self.tf_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.tf_combo.setMinimumContentsLength(10)
        self.tf_combo.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.tf_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.tf_combo.setToolTip("Performance timeframe")
        self.tf_combo.currentIndexChanged.connect(self._on_timeframe_changed)
        sf_layout.addWidget(self.tf_combo)
        sb_outer.addWidget(sb_footer, 0)

        for _btn in (
            self.size_cap_btn,
            self.size_eq_btn,
            self.size_dv_btn,
            self.color_pct_btn,
            self.color_sector_btn,
            self.watch_only_btn,
            *self._alert_buttons.values(),
        ):
            _btn.setMinimumWidth(0)
            _btn.setSizePolicy(
                QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
            )
            _btn.setMaximumWidth(10_000)

        outer.addWidget(self.sidebar)

        # ---- Right Column: Seamless Topbar + Borderless Map + Bottombar -----
        self._right_col = QWidget(root)
        self._right_col.setObjectName("rightCol")
        self._right_col.setMouseTracking(True)
        right_layout = QVBoxLayout(self._right_col)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)

        # Seamless Finviz-style top bar (#1c1f26)
        topbar = QFrame(self._right_col)
        topbar.setObjectName("titlebar")
        topbar.setFixedHeight(38)
        topbar.setMouseTracking(True)
        topbar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._topbar = topbar
        tb_layout = QHBoxLayout(topbar)
        tb_layout.setContentsMargins(10, 0, 0, 0)
        tb_layout.setSpacing(6)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search ticker or asset...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.search_input.addAction(
            _make_svg_icon(SVG_SEARCH, color="#7e8594", size=13),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        self.search_input.setMinimumWidth(110)
        self.search_input.setMaximumWidth(270)
        self.search_input.setFixedHeight(26)
        self.search_input.textChanged.connect(self._on_search_changed)
        tb_layout.addWidget(self.search_input, 1)

        # Subtle pill for manual polling interval (seconds + Enter)
        self._poll_island = QFrame()
        self._poll_island.setObjectName("glassIsland")
        self._poll_island.setFixedHeight(26)
        pi_layout = QHBoxLayout(self._poll_island)
        pi_layout.setContentsMargins(7, 0, 7, 0)
        pi_layout.setSpacing(3)

        poll_icon_lbl = QLabel()
        poll_icon_lbl.setPixmap(_make_svg_icon(SVG_CLOCK, color="#7e8594", size=12).pixmap(12, 12))
        poll_icon_lbl.setToolTip("Refresh interval in seconds (press Enter to apply)")
        pi_layout.addWidget(poll_icon_lbl)

        self.poll_input = QLineEdit()
        self.poll_input.setObjectName("pollInput")
        default_sec_str = f"{int(poll_interval)}" if float(poll_interval).is_integer() else f"{poll_interval:g}"
        self.poll_input.setText(default_sec_str)
        self.poll_input.setPlaceholderText("5")
        self.poll_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.poll_input.setFixedWidth(24)
        self.poll_input.setToolTip("Refresh interval in seconds — type a number and press Enter")
        self.poll_input.returnPressed.connect(self._on_manual_poll_changed)
        pi_layout.addWidget(self.poll_input)

        poll_unit = QLabel("s")
        poll_unit.setStyleSheet("color: #7e8594; font-size: 11px; font-weight: 500;")
        pi_layout.addWidget(poll_unit)
        tb_layout.addWidget(self._poll_island)

        tb_layout.addSpacing(4)

        self.color_mode_badge = QLabel("VS SECTOR")
        self.color_mode_badge.setFixedHeight(20)
        self.color_mode_badge.setStyleSheet(
            "color: #ffffff; background-color: #3291ee; border-radius: 4px;"
            " font-size: 9px; font-weight: 700; padding: 0px 6px;"
            " margin-right: 4px;"
        )
        self.color_mode_badge.setToolTip(
            "Colors show how far each asset is from its sector average.\n"
            "The percentage on each tile is still its real move."
        )
        self.color_mode_badge.setVisible(False)
        tb_layout.addWidget(self.color_mode_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet("color: #f59e0b; font-size: 7px;")
        tb_layout.addWidget(self._status_dot)

        self.status_label = QLabel("Connecting...")
        self.status_label.setStyleSheet("color: #8c92a0; font-size: 11px; font-weight: 400;")
        self.status_label.setMinimumWidth(0)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        tb_layout.addWidget(self.status_label, 0)

        self._status_pill = QFrame()
        self._status_pill.setVisible(False)
        self._status_pill.setFixedSize(0, 0)

        tb_layout.addSpacing(6)

        self._session_dot = QLabel("●")
        self._session_dot.setStyleSheet("color: #6b7280; font-size: 7px;")
        tb_layout.addWidget(self._session_dot)

        self.session_label = QLabel("US —")
        self.session_label.setMinimumWidth(0)
        self.session_label.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred
        )
        self.session_label.setStyleSheet("color: #8c92a0; font-size: 11px; font-weight: 400;")
        tb_layout.addWidget(self.session_label)

        self._session_pill = QFrame()
        self._session_pill.setVisible(False)
        self._session_pill.setFixedSize(0, 0)

        tb_layout.addStretch(1)

        # Quiet Finviz-style right icon cluster
        self._tb_sep_left = self._separator()
        tb_layout.addWidget(self._tb_sep_left)

        self.zoom_btn = QPushButton("1.0x")
        self.zoom_btn.setObjectName("iconBtn")
        self.zoom_btn.setIcon(_make_svg_icon(SVG_ZOOM_RESET, color="#8c92a0", size=13))
        self.zoom_btn.setIconSize(QSize(13, 13))
        self.zoom_btn.setFixedHeight(28)
        self.zoom_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zoom_btn.setToolTip("Mouse wheel on map to zoom in/out; click or Ctrl+0 to reset")
        self.zoom_btn.clicked.connect(lambda: self.canvas.reset_zoom())
        tb_layout.addWidget(self.zoom_btn)

        self.pin_btn = QPushButton()
        self.pin_btn.setObjectName("iconBtn")
        self.pin_btn.setIcon(_make_svg_icon(SVG_PIN, color="#8c92a0", size=14))
        self.pin_btn.setIconSize(QSize(14, 14))
        self.pin_btn.setCheckable(True)
        self.pin_btn.setFixedSize(28, 28)
        self.pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pin_btn.setToolTip("Pin window always on top (corner mode)")
        self.pin_btn.toggled.connect(self._toggle_pin_on_top)
        tb_layout.addWidget(self.pin_btn)

        self.fullscreen_btn = QPushButton()
        self.fullscreen_btn.setObjectName("iconBtn")
        self.fullscreen_btn.setIcon(_make_svg_icon(SVG_EXPAND, color="#8c92a0", size=14))
        self.fullscreen_btn.setIconSize(QSize(14, 14))
        self.fullscreen_btn.setFixedSize(28, 28)
        self.fullscreen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fullscreen_btn.setToolTip("Fullscreen map (F11)")
        self.fullscreen_btn.clicked.connect(self._toggle_map_fullscreen)
        tb_layout.addWidget(self.fullscreen_btn)

        self._tb_sep_right = self._separator()
        tb_layout.addWidget(self._tb_sep_right)

        # Native Windows-style caption buttons (46x38, zero inter-button gap,
        # flush top-right; parented directly to topbar via nested QHBoxLayout).
        win_ctrl_layout = QHBoxLayout()
        win_ctrl_layout.setContentsMargins(0, 0, 0, 0)
        win_ctrl_layout.setSpacing(0)

        self.min_btn = QPushButton()
        self.min_btn.setObjectName("winBtn")
        self.min_btn.setIcon(_make_caption_icon(SVG_WIN_MIN, size=14))
        self.min_btn.setIconSize(QSize(14, 14))
        self.min_btn.setFixedSize(46, 38)
        self.min_btn.setToolTip("Minimize")
        self.min_btn.clicked.connect(self.showMinimized)
        win_ctrl_layout.addWidget(self.min_btn)

        self.max_btn = QPushButton()
        self.max_btn.setObjectName("winBtn")
        self.max_btn.setIcon(_make_caption_icon(SVG_WIN_MAX, size=14))
        self.max_btn.setIconSize(QSize(14, 14))
        self.max_btn.setFixedSize(46, 38)
        self.max_btn.setToolTip("Maximize / restore")
        self.max_btn.clicked.connect(self._toggle_maximized)
        win_ctrl_layout.addWidget(self.max_btn)

        self.close_btn = QPushButton()
        self.close_btn.setObjectName("winCloseBtn")
        self.close_btn.setIcon(_make_caption_icon(SVG_WIN_CLOSE, size=14))
        self.close_btn.setIconSize(QSize(14, 14))
        self.close_btn.setFixedSize(46, 38)
        self.close_btn.setToolTip("Close")
        self.close_btn.clicked.connect(self.close)
        win_ctrl_layout.addWidget(self.close_btn)

        tb_layout.addLayout(win_ctrl_layout)

        topbar.installEventFilter(self)
        right_layout.addWidget(topbar)

        # Compact 8-Currency FX Strength Meter strip (shown when Currencies are live)
        fx_strip = QFrame(self._right_col)
        fx_strip.setObjectName("fxStrengthStrip")
        fx_strip.setFixedHeight(32)
        fx_strip.setMouseTracking(True)
        fx_strip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._fx_strip = fx_strip
        fx_layout = QHBoxLayout(fx_strip)
        fx_layout.setContentsMargins(6, 3, 6, 4)
        fx_layout.setSpacing(4)

        self._fx_title_lbl = QLabel("FX · 1D")
        self._fx_title_lbl.setStyleSheet(
            "color: #7e8594; font-size: 10px; font-weight: 700; letter-spacing: 0.5px;"
            " padding-right: 2px;"
        )
        self._fx_title_lbl.setToolTip(
            "Live G8 currency relative strength (strongest → weakest).\n"
            "Click any currency to isolate its 7 forex pairs on the heatmap."
        )
        fx_layout.addWidget(self._fx_title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self._fx_pills: list[_FxStrengthPill] = []
        for i in range(len(G8_CURRENCIES)):
            pill = _FxStrengthPill(fx_strip)
            pill.setVisible(False)
            pill.clicked.connect(lambda _=False, idx=i: self._on_fx_pill_clicked(idx))
            fx_layout.addWidget(pill, 1)
            self._fx_pills.append(pill)

        fx_strip.hide()
        right_layout.addWidget(fx_strip)

        # Borderless treemap container sitting flush on #1c1f26
        canvas_frame = QFrame(self._right_col)
        canvas_frame.setObjectName("canvasFrame")
        canvas_frame.setMouseTracking(True)
        self._canvas_frame = canvas_frame
        cf_layout = QVBoxLayout(canvas_frame)
        cf_layout.setContentsMargins(6, 2, 6, 2)
        cf_layout.setSpacing(0)
        self._canvas_frame_layout = cf_layout

        self.canvas = TreemapCanvas()
        self.canvas.zoom_changed.connect(self._on_zoom_changed)
        self.canvas.pin_toggled.connect(self._on_pin_toggled)
        self.canvas.asset_activated.connect(self._on_asset_activated)
        self.canvas.watch_toggled.connect(self._toggle_watch)
        cf_layout.addWidget(self.canvas)
        right_layout.addWidget(canvas_frame, 1)

        # Seamless Finviz-style bottom bar (#1c1f26) with discrete 7-chip legend
        bottombar = QFrame(self._right_col)
        bottombar.setObjectName("statusbar")
        bottombar.setMouseTracking(True)
        self._bottombar = bottombar
        bottombar.setFixedHeight(32)
        bottombar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bb_layout = QHBoxLayout(bottombar)
        bb_layout.setContentsMargins(10, 0, 8, 2)
        bb_layout.setSpacing(8)

        self.summary_label = QLabel("Waiting for data...")
        self.summary_label.setStyleSheet("color: #7e8594; font-size: 11px; font-weight: 400;")
        self.summary_label.setMinimumWidth(0)
        self.summary_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        bb_layout.addWidget(self.summary_label, 1, Qt.AlignmentFlag.AlignVCenter)

        # Official Finviz discrete 7-chip legend drawn live from color_stops()
        self._legend = QFrame(bottombar)
        self._legend.setObjectName("scaleLegend")
        self._legend.setToolTip("Color scale — move percent at the active timeframe")
        leg_layout = QHBoxLayout(self._legend)
        leg_layout.setContentsMargins(0, 0, 0, 0)
        leg_layout.setSpacing(2)

        self._legend_chips: list[QLabel] = []
        for _ in range(len(color_stops())):
            chip = QLabel()
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setFixedHeight(19)
            chip.setMinimumWidth(34)
            leg_layout.addWidget(chip)
            self._legend_chips.append(chip)

        self._legend_lo = self._legend_chips[0]
        self._legend_mid = self._legend_chips[len(self._legend_chips) // 2]
        self._legend_hi = self._legend_chips[-1]

        bb_layout.addWidget(self._legend, 0, Qt.AlignmentFlag.AlignVCenter)
        self._refresh_legend_labels(self._filter_state.timeframe)

        right_layout.addWidget(bottombar)
        outer.addWidget(self._right_col, 1)

        # Smooth slide-in / slide-out animation for collapsed hover drawer
        self._drawer_anim = QVariantAnimation(self)
        self._drawer_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._drawer_anim.valueChanged.connect(self._on_drawer_anim_step)
        self._drawer_anim.finished.connect(self._on_drawer_anim_finished)

        self._hover_leave_timer = QTimer(self)
        self._hover_leave_timer.setInterval(90)
        self._hover_leave_timer.timeout.connect(self._check_hover_drawer_leave)

        # Install event filters on edge-touching widgets so 0px full-bleed
        # margins stay smoothly resizable along all 8 edges and corners.
        self._edge_widgets = (
            root,
            self.collapsed_rail,
            self.sidebar,
            self.sb_scroll.viewport(),
            self._sb_footer,
            self._right_col,
            self._topbar,
            self._fx_strip,
            self._canvas_frame,
            self.canvas,
            self._bottombar,
        )
        for w in self._edge_widgets:
            w.installEventFilter(self)

        # Keyboard shortcuts
        QShortcut(QKeySequence("Ctrl+="), self, activated=lambda: self.canvas.zoom_toward(1.25))
        QShortcut(QKeySequence("Ctrl++"), self, activated=lambda: self.canvas.zoom_toward(1.25))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self.canvas.zoom_toward(1.0 / 1.25))
        QShortcut(QKeySequence("Ctrl+0"), self, activated=lambda: self.canvas.reset_zoom())
        QShortcut(QKeySequence("F11"), self, activated=self._toggle_map_fullscreen)
        QShortcut(QKeySequence("Escape"), self, activated=self._escape)
        QShortcut(QKeySequence("Ctrl+S"), self, activated=self._save_screenshot)
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)

        # Flip the session badge at the bell even if snapshots stall (e.g. closed
        # market, quiet feed). 30s is well inside any meaningful boundary.
        self._session_timer = QTimer(self)
        self._session_timer.setInterval(30_000)
        self._session_timer.timeout.connect(self._refresh_session_state)
        self._session_timer.start()
        self._refresh_session_state()

    def _toggle_sidebar(self, checked: bool) -> None:
        self._set_sidebar_pinned(checked)

    @staticmethod
    def _separator() -> QFrame:
        """Thin vertical rule used to group the title-bar icon cluster."""
        line = QFrame()
        line.setObjectName("titleSeparator")
        line.setFixedSize(1, 14)
        return line

    def _set_sidebar_pinned(self, pinned: bool) -> None:
        if pinned == self._sidebar_pinned:
            return
        self._sidebar_pinned = pinned
        self._hover_leave_timer.stop()
        self._drawer_anim.stop()
        self._drawer_open = False
        self._drawer_target_open = False

        self.sidebar_btn.blockSignals(True)
        self.sidebar_btn.setChecked(pinned)
        self.sidebar_btn.blockSignals(False)

        if pinned:
            self.collapsed_rail.hide()
            if self._center_layout.indexOf(self.sidebar) < 0:
                self._center_layout.insertWidget(1, self.sidebar)
            self.sidebar.setFixedWidth(self._sidebar_width)
            self.sidebar.show()
        else:
            self._center_layout.removeWidget(self.sidebar)
            self.sidebar.hide()
            self.collapsed_rail.show()
        self._update_responsive_chrome()

    def _show_hover_drawer(self) -> None:
        if self._sidebar_pinned or self._drawer_target_open:
            return
        self._drawer_target_open = True
        self._drawer_open = True
        h = max(120, self._center_area.height())
        start_x = self.sidebar.x() if self.sidebar.isVisible() else -self._sidebar_width
        self.sidebar.setGeometry(start_x, 0, self._sidebar_width, h)
        self.sidebar.show()
        self.sidebar.raise_()
        self._drawer_anim.stop()
        self._drawer_anim.setDuration(170)
        self._drawer_anim.setStartValue(start_x)
        self._drawer_anim.setEndValue(0)
        self._drawer_anim.start()
        self._hover_leave_timer.start()

    def _hide_hover_drawer(self) -> None:
        if self._sidebar_pinned or not self._drawer_target_open:
            return
        self._drawer_target_open = False
        self._hover_leave_timer.stop()
        self._drawer_anim.stop()
        self._drawer_anim.setDuration(140)
        self._drawer_anim.setStartValue(self.sidebar.x())
        self._drawer_anim.setEndValue(-self._sidebar_width)
        self._drawer_anim.start()

    def _on_drawer_anim_step(self, value: object) -> None:
        x = int(value)  # type: ignore[arg-type]
        h = max(120, self._center_area.height())
        self.sidebar.setGeometry(x, 0, self._sidebar_width, h)

    def _on_drawer_anim_finished(self) -> None:
        if not self._sidebar_pinned and not self._drawer_target_open:
            self._drawer_open = False
            self.sidebar.hide()

    def _check_hover_drawer_leave(self) -> None:
        if self._sidebar_pinned or not self._drawer_target_open:
            self._hover_leave_timer.stop()
            return
        if self.tf_combo.view().isVisible():
            return
        gpos = QCursor.pos()
        in_sidebar = self.sidebar.isVisible() and self.sidebar.rect().contains(
            self.sidebar.mapFromGlobal(gpos)
        )
        in_rail = self.collapsed_rail.isVisible() and self.collapsed_rail.rect().contains(
            self.collapsed_rail.mapFromGlobal(gpos)
        )
        if not in_sidebar and not in_rail:
            self._hide_hover_drawer()

    # ---- Frameless window: drag to move, edges to resize, double-click to maximize ----

    _EDGE_MARGIN = 6

    def _sync_native_window_chrome(self) -> None:
        """Apply native Windows 11 rounded corners & drop shadow when unmaximized."""
        want_rounded = (
            not self.isMaximized()
            and not self.isFullScreen()
            and not getattr(self, "_map_fullscreen", False)
        )
        dwm_rounded = apply_dwm_to_widget(self, rounded=want_rounded)
        root = self.centralWidget()
        if root is not None and bool(root.property("dwmRounded")) != dwm_rounded:
            root.setProperty("dwmRounded", dwm_rounded)
            root.style().unpolish(root)
            root.style().polish(root)

    def _sync_max_button_icon(self) -> None:
        if self.isMaximized():
            self.max_btn.setIcon(_make_caption_icon(SVG_WIN_RESTORE, size=14))
            self.max_btn.setToolTip("Restore down")
        else:
            self.max_btn.setIcon(_make_caption_icon(SVG_WIN_MAX, size=14))
            self.max_btn.setToolTip("Maximize")

    def _toggle_maximized(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_max_button_icon()
        self._sync_native_window_chrome()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._sync_native_window_chrome()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_max_button_icon()
            self._sync_native_window_chrome()

    def _edge_at(self, pos: QPoint) -> Qt.Edge | None:
        """Return the resize edge(s) under a local position, None inside the body."""
        m = self._EDGE_MARGIN
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        on_l, on_r = x <= m, x >= w - m
        on_t, on_b = y <= m, y >= h - m
        if on_t and on_l:
            return Qt.Edge.TopEdge | Qt.Edge.LeftEdge
        if on_t and on_r:
            return Qt.Edge.TopEdge | Qt.Edge.RightEdge
        if on_b and on_l:
            return Qt.Edge.BottomEdge | Qt.Edge.LeftEdge
        if on_b and on_r:
            return Qt.Edge.BottomEdge | Qt.Edge.RightEdge
        if on_t:
            return Qt.Edge.TopEdge
        if on_b:
            return Qt.Edge.BottomEdge
        if on_l:
            return Qt.Edge.LeftEdge
        if on_r:
            return Qt.Edge.RightEdge
        return None

    @staticmethod
    def _edge_cursor(edge: Qt.Edge) -> Qt.CursorShape | None:
        has_l = bool(edge & Qt.Edge.LeftEdge)
        has_r = bool(edge & Qt.Edge.RightEdge)
        has_t = bool(edge & Qt.Edge.TopEdge)
        has_b = bool(edge & Qt.Edge.BottomEdge)
        horiz = (has_l and has_t) or (has_r and has_b)
        vert = (has_r and has_t) or (has_l and has_b)
        if horiz or vert:
            return Qt.CursorShape.SizeFDiagCursor if horiz else Qt.CursorShape.SizeBDiagCursor
        if has_l or has_r:
            return Qt.CursorShape.SizeHorCursor
        if has_t or has_b:
            return Qt.CursorShape.SizeVerCursor
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            gp = event.globalPosition().toPoint()
            edge = self._edge_at(event.position().toPoint())
            if edge is not None:
                # Prefer the OS resize loop: it handles snapping, min/max size
                # and multi-monitor DPI correctly, unlike manual setGeometry.
                handle = self.windowHandle()
                if handle is not None and handle.startSystemResize(edge):
                    event.accept()
                    return
                self._resize_edge = edge
                self._resize_start_geo = self.geometry()
                self._resize_start_pos = gp
                event.accept()
                return
        super().mousePressEvent(event)

    def _update_edge_cursor(self, pos: QPoint) -> None:
        """Show the resize cursor on the frameless window's sizing border."""
        if self._resize_edge is not None or self.isMaximized():
            return
        edge = self._edge_at(pos)
        cursor = self._edge_cursor(edge) if edge is not None else None
        if cursor is not None:
            self.setCursor(cursor)
        else:
            self.unsetCursor()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge is not None and self._resize_start_geo is not None:
            self._apply_resize(event.globalPosition().toPoint())
            event.accept()
            return
        self._update_edge_cursor(event.position().toPoint())
        super().mouseMoveEvent(event)

    def _apply_resize(self, gp: QPoint) -> None:
        if self._resize_start_geo is None or self._resize_start_pos is None:
            return
        edge = self._resize_edge
        if edge is None:
            return
        g0, p0 = self._resize_start_geo, self._resize_start_pos
        dx, dy = gp.x() - p0.x(), gp.y() - p0.y()
        nx, ny, nw, nh = g0.x(), g0.y(), g0.width(), g0.height()

        if edge & Qt.Edge.LeftEdge:
            nw = max(self.minimumWidth(), g0.width() - dx)
            nx = g0.x() + (g0.width() - nw)
        if edge & Qt.Edge.RightEdge:
            nw = max(self.minimumWidth(), g0.width() + dx)
        if edge & Qt.Edge.TopEdge:
            nh = max(self.minimumHeight(), g0.height() - dy)
            ny = g0.y() + (g0.height() - nh)
        if edge & Qt.Edge.BottomEdge:
            nh = max(self.minimumHeight(), g0.height() + dy)

        self.setGeometry(nx, ny, nw, nh)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge is not None:
            self._resize_edge = None
            self._resize_start_geo = None
            self._resize_start_pos = None
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._resize_edge is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        et = event.type()

        # Edge-to-edge frameless resize: any edge-touching widget reports
        # pointer activity within _EDGE_MARGIN of the outer window perimeter.
        if (
            watched in getattr(self, "_edge_widgets", ())
            and not self.isMaximized()
            and not getattr(self, "_map_fullscreen", False)
        ):
            if et == QEvent.Type.MouseMove:
                if self._resize_edge is not None and self._resize_start_geo is not None:
                    self._apply_resize(event.globalPosition().toPoint())
                    return True
                wpos = watched.mapTo(self, event.position().toPoint())
                edge = self._edge_at(wpos)
                if watched is self.centralWidget():
                    self._update_edge_cursor(wpos)
                elif edge is not None:
                    self._update_edge_cursor(wpos)
                elif self._resize_edge is None:
                    self.unsetCursor()
            elif et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                wpos = watched.mapTo(self, event.position().toPoint())
                edge = self._edge_at(wpos)
                if edge is not None:
                    handle = self.windowHandle()
                    if handle is not None and handle.startSystemResize(edge):
                        return True
                    self._resize_edge = edge
                    self._resize_start_geo = self.geometry()
                    self._resize_start_pos = event.globalPosition().toPoint()
                    return True
            elif et == QEvent.Type.MouseButtonRelease and self._resize_edge is not None:
                self._resize_edge = None
                self._resize_start_geo = None
                self._resize_start_pos = None
                self.unsetCursor()
                return True

        if watched is getattr(self, "_topbar", None):
            # The topbar is the title bar: drag empty space, double-click maximizes.
            if et == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._drag_offset = (
                        event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                    )
                    return True
            elif et == QEvent.Type.MouseMove:
                if self._drag_offset is not None and not self.isMaximized():
                    self.move(event.globalPosition().toPoint() - self._drag_offset)
                    return True
            elif et == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
                return True
            elif et == QEvent.Type.MouseButtonDblClick:
                self._toggle_maximized()
                return True
        elif et == QEvent.Type.Enter and watched is getattr(self, "collapsed_rail", None):
            if not self._sidebar_pinned:
                self._show_hover_drawer()
        elif et == QEvent.Type.Leave and watched is getattr(self, "sidebar", None):
            if not self._sidebar_pinned and self._drawer_target_open:
                self._hover_leave_timer.start()
        return super().eventFilter(watched, event)

    def _on_zoom_changed(self, zoom: float) -> None:
        self.zoom_btn.setText(f"{zoom:.1f}x")

    def _toggle_pin_on_top(self, checked: bool) -> None:
        geom = self.geometry()
        # setWindowFlag recreates the native window; re-assert frameless so the
        # title bar does not come back when pinning toggles.
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.setGeometry(geom)
        self.show()

    def _toggle_map_fullscreen(self) -> None:
        """Fill the screen with the treemap only: no topbar, sidebar or legend."""
        if getattr(self, "_map_fullscreen", False):
            self._exit_map_fullscreen()
        else:
            self._enter_map_fullscreen()

    def _save_screenshot(self) -> None:
        """Save the map as a PNG (Ctrl+S).

        Captures the canvas rather than the window: the point is to share the
        map, and the surrounding chrome carries nothing a reader needs.
        """
        stamp = time.strftime("%Y%m%d-%H%M%S")
        start_dir = self._screenshot_dir or str(Path.home())
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Save map as image",
            str(Path(start_dir) / f"market-map-{stamp}.png"),
            "PNG image (*.png)",
        )
        if not path:
            return
        # Strip first: a trailing space would defeat the suffix check and append
        # a second extension.
        path = path.strip()
        if not path.lower().endswith(".png"):
            path += ".png"
        try:
            if self.canvas.grab().save(path, "PNG"):
                self._screenshot_dir = str(Path(path).parent)
                self._report(f"Saved {Path(path).name}")
            else:
                self._report("Could not save image")
        except Exception as exc:  # pragma: no cover - filesystem failure
            self._report(f"Save failed: {exc}")

    def _report(self, message: str) -> None:
        """Surface a one-off message.

        The status bar is hidden in map fullscreen and at narrow widths, which
        are exactly the situations where someone takes a screenshot — so mirror
        the message as a brief on-canvas toast there.
        """
        self.status_label.setText(message)
        if getattr(self, "_map_fullscreen", False) or not self.status_label.isVisible():
            self.canvas.show_toast(message)

    def _focus_search(self) -> None:
        if self.search_input.isVisible():
            self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.search_input.selectAll()

    def _escape(self) -> None:
        """Esc leaves fullscreen first; otherwise clears FX currency filter or search."""
        if getattr(self, "_map_fullscreen", False):
            self._exit_map_fullscreen()
        elif self._filter_state.fx_currency or self.search_input.text():
            self._filter_state.fx_currency = None
            if self.search_input.text():
                self.search_input.clear()
            else:
                self._apply_filters()

    def _enter_map_fullscreen(self) -> None:
        if getattr(self, "_map_fullscreen", False):
            return
        # Remember what to restore; geometry is saved so the window comes back
        # exactly as it was rather than snapping to a default size.
        self._pre_fs_geometry = self.geometry()
        self._pre_fs_pinned = self._sidebar_pinned
        self._map_fullscreen = True

        # Hide the chrome. The canvas widget itself is never re-parented, so
        # zoom/pan state and the paint cache survive the round trip.
        self._topbar.hide()
        self._fx_strip.hide()
        self._bottombar.hide()
        self._set_sidebar_pinned(False)
        self.collapsed_rail.hide()
        self.sidebar.hide()
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self._outer_layout.setSpacing(0)
        self._canvas_frame_layout.setContentsMargins(0, 0, 0, 0)
        root = self.centralWidget()
        if root is not None:
            root.setObjectName("rootFullscreen")
            root.style().unpolish(root)
            root.style().polish(root)
        self._canvas_frame.setObjectName("canvasFrameFullscreen")
        self._canvas_frame.setStyleSheet(
            "QFrame#canvasFrameFullscreen { border: none; border-radius: 0px; background: #1c1f26; }"
        )
        self.fullscreen_btn.setIcon(_make_svg_icon(SVG_COLLAPSE, color="#8c92a0", size=14))
        self.fullscreen_btn.setToolTip("Exit fullscreen (Esc)")
        self.showFullScreen()
        self._sync_native_window_chrome()
        self.canvas.reset_zoom()

    def _exit_map_fullscreen(self) -> None:
        if not getattr(self, "_map_fullscreen", False):
            return
        self._map_fullscreen = False
        self.showNormal()
        if self._pre_fs_geometry is not None:
            self.setGeometry(self._pre_fs_geometry)
        self._topbar.show()
        self._bottombar.show()
        self._outer_layout.setContentsMargins(0, 0, 0, 0)
        self._outer_layout.setSpacing(0)
        self._canvas_frame_layout.setContentsMargins(6, 2, 6, 2)
        root = self.centralWidget()
        if root is not None:
            root.setObjectName("root")
            root.style().unpolish(root)
            root.style().polish(root)
        self._canvas_frame.setStyleSheet("")
        self._canvas_frame.setObjectName("canvasFrame")
        self._set_sidebar_pinned(self._pre_fs_pinned)
        if not self._pre_fs_pinned:
            self.collapsed_rail.show()
        self.fullscreen_btn.setIcon(_make_svg_icon(SVG_EXPAND, color="#8c92a0", size=14))
        self.fullscreen_btn.setToolTip("Fullscreen map (F11)")
        self._sync_native_window_chrome()
        self._update_responsive_chrome()

    def _set_size_mode(self, mode: SizeMode) -> None:
        self._filter_state.size_mode = mode
        self.size_cap_btn.setChecked(mode == SizeMode.MARKET_CAP)
        self.size_eq_btn.setChecked(mode == SizeMode.EQUAL)
        self.size_dv_btn.setChecked(mode == SizeMode.DOLLAR_VOLUME)
        self._apply_filters()

    def _on_watch_only_toggled(self, checked: bool) -> None:
        self._filter_state.watch_only = checked
        self.watch_only_btn.setIcon(
            _make_svg_icon(SVG_STAR, color="#ffd24a" if checked else "#d0d5df", size=13)
        )
        self._apply_filters()

    def _set_color_mode(self, mode: ColorMode) -> None:
        self._filter_state.color_mode = mode
        self.color_pct_btn.setChecked(mode is ColorMode.PERCENT)
        self.color_sector_btn.setChecked(mode is ColorMode.RELATIVE_SECTOR)
        self.canvas.set_color_mode(mode)
        # Re-evaluate topbar visibility so the VS SECTOR badge never causes
        # overflow on narrow windows.
        self._update_responsive_chrome()
        self._apply_filters()

    def _set_alert_threshold(
        self, threshold: float | None, *, announce: bool = True
    ) -> None:
        # A threshold of zero or less would ring nothing while reporting
        # "Alerting on moves of ±-1%"; treat it as off.
        if threshold is not None and threshold <= 0:
            threshold = None
        self._filter_state.alert_threshold = threshold
        for pct, btn in self._alert_buttons.items():
            btn.setChecked(threshold == pct)
        self.canvas.set_alert_threshold(threshold)
        if announce:
            self._report(
                "Alerts off" if threshold is None
                else f"Alerting on moves of ±{threshold:g}%"
            )

    def _refresh_legend_labels(self, timeframe: Timeframe) -> None:
        """Update Finviz's 7 discrete legend chips from the live color stops.

        In relative mode the scale measures percentage POINTS against a sector
        average, not raw percent, so the chips reflect that window directly.
        """
        stops = color_stops()
        n = len(stops)
        if self.canvas.color_mode is ColorMode.RELATIVE_SECTOR:
            window = self.canvas._last_relative_scale or RELATIVE_COLOR_FLOOR
            labels: list[str] = []
            for idx, (val, _) in enumerate(stops):
                scaled = (val / 3.0) * window
                if idx == 0:
                    labels.append(f"-{window:.1f}pp")
                elif idx == n - 1:
                    labels.append(f"+{window:.1f}pp")
                elif val == 0.0:
                    labels.append("avg")
                else:
                    labels.append(f"{scaled:+.1f}")
            self._legend.setToolTip(
                "Colour scale — percentage points vs sector average"
            )
        else:
            scale = TIMEFRAME_COLOR_SCALE.get(timeframe, 3.0)
            labels = []
            for val, _ in stops:
                scaled = round((val / 3.0) * scale)
                if scaled == 0:
                    labels.append("0%")
                else:
                    labels.append(f"{scaled:+d}%")
            self._legend.setToolTip(
                "Color scale — move percent at the active timeframe"
            )

        for chip, label, (_, rgb) in zip(self._legend_chips, labels, stops):
            chip.setText(label)
            chip.setStyleSheet(
                f"background-color: rgb({rgb[0]}, {rgb[1]}, {rgb[2]});"
                " color: #ffffff; border-radius: 2px;"
                " font-size: 10px; font-weight: 600; padding: 0px 5px;"
            )

    def _on_timeframe_changed(self) -> None:
        raw = self.tf_combo.currentData()
        if raw is not None:
            self._filter_state.timeframe = Timeframe(raw)
            self._refresh_legend_labels(self._filter_state.timeframe)
            self._apply_filters()

    def _restore_ui_state(self) -> set[AssetCategory]:
        """Apply persisted window/UI state; corrupt values fall back to defaults.

        Category visibility is deliberately NOT restored: every launch starts
        with all asset classes selected so Stocks, Indexes, Cryptos, Bonds,
        Currencies and Commodities all load together on the first poll. A stale saved subset
        would silently keep the worker from ever opening the other tabs.

        Returns the enabled-category set to hand to the worker."""
        s = self._settings
        restored_categories: set[AssetCategory] = set(AssetCategory)
        for cat, cb in self.category_checks.items():
            cb.blockSignals(True)
            cb.setChecked(True)
            cb.blockSignals(False)
        self._filter_state.enabled_categories = set(restored_categories)

        geo = s.value("v1/geometry")
        if geo is not None:
            self.restoreGeometry(geo)

        pinned = _settings_bool(s.value("v1/sidebar_pinned"))
        if pinned is not None:
            self._set_sidebar_pinned(pinned)

        pin_top = _settings_bool(s.value("v1/pin_on_top"))
        if pin_top is not None:
            self.pin_btn.setChecked(pin_top)

        tf_raw = s.value("v1/timeframe")
        if isinstance(tf_raw, str):
            try:
                tf = Timeframe(tf_raw)
            except ValueError:
                tf = None
            if tf is not None:
                idx = self.tf_combo.findData(tf.value)
                if idx >= 0:
                    # Fires _on_timeframe_changed -> state + legend labels update
                    self.tf_combo.setCurrentIndex(idx)

        sm_raw = s.value("v1/size_mode")
        if isinstance(sm_raw, str):
            try:
                self._set_size_mode(SizeMode(sm_raw))
            except ValueError:
                pass

        # Category checkboxes intentionally ignored here (see docstring):
        # they always start fully checked so all feeds load together.

        excl_raw = s.value("v1/excluded_groups")
        if isinstance(excl_raw, str):
            excl_raw = [excl_raw]
        if isinstance(excl_raw, list):
            self._filter_state.excluded_groups = {str(g) for g in excl_raw if g}

        # Sector pins, stored as "Category=Group" so the owning class is
        # unambiguous when two classes share a group name. An empty group is
        # rejected: it matches no asset, and would hide the whole class with no
        # sidebar row or map header left to unpin it.
        pins_raw = s.value("v1/pinned_groups")
        if isinstance(pins_raw, str):
            pins_raw = [pins_raw]
        if isinstance(pins_raw, list):
            pins: dict[AssetCategory, str] = {}
            for entry in pins_raw:
                text = str(entry or "")
                cat_txt, sep, group = text.partition("=")
                # Reject a blank group, but store the name VERBATIM: stripping
                # it would stop a group whose real name has surrounding spaces
                # from matching, so the pin would survive the save and then
                # silently evaporate on the next restart.
                if not sep or not group.strip():
                    continue
                try:
                    pins[AssetCategory(cat_txt)] = group
                except ValueError:
                    continue
            self._filter_state.pinned_groups = pins

        # Search query. Restored into the box without re-entering the filter
        # pass; the first snapshot applies it.
        search_raw = s.value("v1/search_query")
        if isinstance(search_raw, str) and search_raw:
            self._filter_state.search_query = search_raw
            self.search_input.blockSignals(True)
            self.search_input.setText(search_raw)
            self.search_input.blockSignals(False)

        # Watchlist. A single starred asset reads back as a bare string.
        watch_raw = s.value("v1/watchlist")
        if isinstance(watch_raw, str):
            watch_raw = [watch_raw]
        if isinstance(watch_raw, list):
            self._filter_state.watchlist = {str(w) for w in watch_raw if w}

        watch_only = _settings_bool(s.value("v1/watch_only"))
        if watch_only is not None:
            self._filter_state.watch_only = watch_only
            self.watch_only_btn.blockSignals(True)
            self.watch_only_btn.setChecked(watch_only)
            self.watch_only_btn.setIcon(
                _make_svg_icon(
                    SVG_STAR, color="#ffd24a" if watch_only else "#d0d5df", size=13
                )
            )
            self.watch_only_btn.blockSignals(False)

        cm_raw = s.value("v1/color_mode")
        if isinstance(cm_raw, str):
            try:
                self._set_color_mode(ColorMode(cm_raw))
            except ValueError:
                pass

        thr = _settings_float(s.value("v1/alert_threshold"))
        if thr is not None and thr > 0:
            self._set_alert_threshold(thr, announce=False)

        return restored_categories

    def _save_settings(self) -> None:
        s = self._settings
        s.setValue("v1/geometry", self.saveGeometry())
        s.setValue("v1/sidebar_pinned", bool(self._sidebar_pinned))
        s.setValue("v1/pin_on_top", bool(self.pin_btn.isChecked()))
        s.setValue("v1/poll_interval", float(self._current_poll_interval))
        s.setValue("v1/timeframe", self._filter_state.timeframe.value)
        s.setValue("v1/size_mode", self._filter_state.size_mode.value)
        s.setValue(
            "v1/categories",
            [
                c.value
                for c in sorted(
                    self._filter_state.enabled_categories, key=lambda c: c.value
                )
            ],
        )
        s.setValue("v1/excluded_groups", sorted(self._filter_state.excluded_groups))
        s.setValue(
            "v1/pinned_groups",
            [
                f"{cat.value}={group}"
                for cat, group in sorted(
                    self._filter_state.pinned_groups.items(), key=lambda kv: kv[0].value
                )
            ],
        )
        s.setValue("v1/search_query", self._filter_state.search_query)
        s.setValue("v1/watchlist", sorted(self._filter_state.watchlist))
        s.setValue("v1/watch_only", bool(self._filter_state.watch_only))
        s.setValue("v1/alert_threshold", float(self._filter_state.alert_threshold or 0.0))
        s.setValue("v1/color_mode", self._filter_state.color_mode.value)
        s.sync()

    def _on_manual_poll_changed(self) -> None:
        text = self.poll_input.text().strip()
        try:
            sec = float(text)
            if sec <= 0:
                raise ValueError("must be positive")
            actual = max(5.0, sec)
            self._current_poll_interval = actual
            if self._worker is not None:
                self._worker.set_poll_interval(actual)
            self.poll_input.setText(f"{int(actual)}" if actual.is_integer() else f"{actual:g}")
            self.poll_input.clearFocus()
            self._poll_island.setStyleSheet("")
        except ValueError:
            self._poll_island.setStyleSheet(
                "QFrame#glassIsland { border: 1px solid rgba(246, 53, 56, 210); background: rgba(246, 53, 56, 28); border-radius: 5px; }"
            )

    def _on_search_changed(self, text: str) -> None:
        self._filter_state.search_query = text
        self._apply_filters()

    def _on_category_toggled(self) -> None:
        enabled = {cat for cat, cb in self.category_checks.items() if cb.isChecked()}
        self._filter_state.enabled_categories = enabled
        if AssetCategory.CURRENCIES not in enabled and self._filter_state.fx_currency:
            self._filter_state.fx_currency = None
        if self._worker is not None:
            self._worker.set_enabled_categories(enabled)
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _update_group_row_style(self, group: str, checked: bool) -> None:
        category = self._pin_group_for(group)
        pinned = (
            category is not None
            and self._filter_state.pinned_groups.get(category) == group
        )
        btn = self._group_checkboxes.get(group)
        if btn is not None:
            btn.setProperty("pinned", pinned)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        pin_btn = self._group_pin_buttons.get(group)
        if pin_btn is not None:
            pin_btn.setProperty("pinned", pinned)
            pin_btn.style().unpolish(pin_btn)
            pin_btn.style().polish(pin_btn)
        nl = self._group_name_labels.get(group)
        if nl is not None:
            if pinned:
                nl.setStyleSheet(
                    "background: transparent; color: #ffffff; font-weight: 500; font-size: 12px;"
                )
            elif checked:
                nl.setStyleSheet(
                    "background: transparent; color: #d6dbe4; font-weight: 400; font-size: 12px;"
                )
            else:
                nl.setStyleSheet(
                    "background: transparent; color: #5b6270; font-weight: 400; font-size: 12px;"
                    " text-decoration: line-through;"
                )
        cl = self._group_count_labels.get(group)
        if cl is not None:
            cnt_color = "#c0c7d6" if pinned else ("#6c7382" if checked else "#4b515e")
            cl.setStyleSheet(f"background: transparent; color: {cnt_color}; font-size: 11px;")

    def _set_all_groups(self, checked: bool) -> None:
        for grp, cb in self._group_checkboxes.items():
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)
            self._update_group_row_style(grp, checked)
            if checked:
                self._filter_state.excluded_groups.discard(grp)
            else:
                self._filter_state.excluded_groups.add(grp)
        self._apply_filters()

    def _on_group_toggled(self, group: str, checked: bool) -> None:
        self._update_group_row_style(group, checked)
        if checked:
            self._filter_state.excluded_groups.discard(group)
        else:
            self._filter_state.excluded_groups.add(group)
        self._apply_filters()

    def _rebuild_group_checkboxes(self) -> None:
        group_counts: dict[str, int] = {}
        for item in self._all_items:
            if item.category in self._filter_state.enabled_categories:
                group_counts[item.group] = group_counts.get(item.group, 0) + 1
        available_groups = sorted(group_counts.keys())

        existing = list(self._group_checkboxes.keys())
        if existing == available_groups:
            for grp, count in group_counts.items():
                lbl = self._group_count_labels.get(grp)
                if lbl is not None:
                    lbl.setText(str(count))
                # Pin state can change without the group list changing.
                pin_btn = self._group_pin_buttons.get(grp)
                if pin_btn is not None:
                    category = self._pin_group_for(grp)
                    active = (
                        category is not None
                        and self._filter_state.pinned_groups.get(category) == grp
                    )
                    pin_btn.setText("⊙" if active else "+")
                    pin_btn.setToolTip(f"Unpin {grp}" if active else f"Show only {grp}")
                cb = self._group_checkboxes.get(grp)
                if cb is not None:
                    self._update_group_row_style(grp, cb.isChecked())
            return

        # Clear existing widgets except trailing stretch
        while self._groups_layout.count() > 1:
            child = self._groups_layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._group_checkboxes.clear()
        self._group_name_labels.clear()
        self._group_count_labels.clear()
        self._group_pin_buttons.clear()

        for grp in available_groups:
            is_checked = grp not in self._filter_state.excluded_groups
            btn = QPushButton()
            btn.setObjectName("mapFilterBtn")
            btn.setCheckable(True)
            btn.setChecked(is_checked)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)

            row_l = QHBoxLayout(btn)
            row_l.setContentsMargins(8, 0, 4, 0)
            row_l.setSpacing(6)
            name_lbl = QLabel(grp)
            name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            cnt_lbl = QLabel(str(group_counts[grp]))
            cnt_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            cnt_lbl.setStyleSheet("background: transparent; color: #6c7382; font-size: 11px;")
            row_l.addWidget(name_lbl, 1)
            row_l.addWidget(cnt_lbl)

            # Sidebar pin toggle. The map header carries the same control, but a
            # pinned sector can be a thin sliver, so this list is the reliable
            # way to pin — and the only reliable way to unpin.
            pin_btn = QPushButton("+")
            pin_btn.setObjectName("rowPinBtn")
            pin_btn.setFixedSize(18, 18)
            pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            pin_group = self._pin_group_for(grp)
            grouped_pin = (
                pin_group is not None
                and self._filter_state.pinned_groups.get(pin_group) == grp
            )
            pin_btn.setText("⊙" if grouped_pin else "+")
            pin_btn.setToolTip(
                f"Unpin {grp}" if grouped_pin else f"Show only {grp}"
            )
            pin_btn.clicked.connect(lambda _=False, g=grp: self._on_sidebar_pin_clicked(g))
            row_l.addWidget(pin_btn)

            btn.toggled.connect(lambda ch, g=grp: self._on_group_toggled(g, ch))
            self._group_checkboxes[grp] = btn
            self._group_name_labels[grp] = name_lbl
            self._group_count_labels[grp] = cnt_lbl
            self._group_pin_buttons[grp] = pin_btn
            self._update_group_row_style(grp, is_checked)
            self._groups_layout.insertWidget(self._groups_layout.count() - 1, btn)

    def _pin_group_for(self, group: str) -> AssetCategory | None:
        """Which asset class a group belongs to (deterministic canonical order)."""
        enabled = self._filter_state.enabled_categories
        for cat in AssetCategory:
            if cat in enabled and self._filter_state.pinned_groups.get(cat) == group:
                return cat
        present = {item.category for item in self._all_items if item.group == group}
        for cat in AssetCategory:
            if cat in enabled and cat in present:
                return cat
        for cat in AssetCategory:
            if cat in present:
                return cat
        return None

    def _on_sidebar_pin_clicked(self, group: str) -> None:
        category = self._pin_group_for(group)
        if category is None:
            return
        toggle_pinned_group(self._filter_state, category, group)
        self.canvas.set_pinned_groups(self._filter_state.pinned_groups)
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _merge_dollar_volumes(self, items: list[AssetItem]) -> list[AssetItem]:
        if not self._dollar_volumes:
            return items
        return [
            replace(it, dollar_volume=self._dollar_volumes.get(it.id, it.dollar_volume))
            for it in items
        ]

    def _on_volumes_ready(self, vols: dict[str, float]) -> None:
        self._dollar_volumes.update(vols)
        self._all_items = self._merge_dollar_volumes(self._all_items)
        if self._filter_state.size_mode == SizeMode.DOLLAR_VOLUME or self._all_items:
            self._apply_filters()

    def _on_snapshot(self, items: list[AssetItem], status: str) -> None:
        # Merge incoming items for enabled categories so hiding a category temporarily
        # preserves the others cleanly while keeping fresh updates.
        if items:
            items = self._session_freezer.apply(items, datetime.now(timezone.utc))
            by_cat: dict[AssetCategory, list[AssetItem]] = {}
            for it in items:
                by_cat.setdefault(it.category, []).append(it)
            kept = [it for it in self._all_items if it.category not in by_cat]
            self._all_items = self._merge_dollar_volumes(kept + items)
            if self._vol_worker is not None:
                self._vol_worker.submit_items(self._all_items)
        self._last_update_str = time.strftime("%H:%M:%S")
        self._status_dot.setStyleSheet("color: #30cc5a; font-size: 9px;")
        self.status_label.setText(f"{status} · {self._last_update_str}")
        self._refresh_session_state()
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _refresh_session_state(self) -> None:
        """Update the US session badge; only repaint on change."""
        now = datetime.now(timezone.utc)
        clock = self._session_freezer.clock
        state = clock.state_at(now)
        if state is self._session_state:
            return
        self._session_state = state
        dot = {
            SessionState.OPEN: "#30cc5a",
            SessionState.PRE: "#f59e0b",
            SessionState.POST: "#f59e0b",
            SessionState.CLOSED: "#6b7280",
        }[state]
        self._session_dot.setStyleSheet(f"color: {dot}; font-size: 8px;")
        text = session_label(state, clock, now)
        self.session_label.setText(text)
        self.session_label.setToolTip(
            f"{state.value} — stocks show the last completed US session while closed. "
            "Indexes, Cryptos, Bonds, Currencies and Commodities are unaffected."
        )
        frozen = state is not SessionState.OPEN
        self.canvas.set_session_note(
            "Last completed US session — not live" if frozen else ""
        )

    def _on_status(self, status: str) -> None:
        is_warn = any(k in status.lower() for k in ("error", "rate", "cool", "warn"))
        if is_warn:
            self.canvas.set_loading(False)
        self._status_dot.setStyleSheet(
            f"color: {'#f63538' if is_warn else '#f59e0b'}; font-size: 9px;"
        )
        self.status_label.setText(status)
        self.canvas.set_overlay_message(status)

    def _verbose_status(self, status: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] [status] {status}", flush=True)

    def _verbose_snapshot(self, items: list, status: str) -> None:
        print(f"[{time.strftime('%H:%M:%S')}] [snapshot] {status}", flush=True)

    def _on_mover_clicked(self, kind: str, idx: int) -> None:
        try:
            ticker = self._mover_tickers[kind][idx]
        except IndexError:
            return
        if ticker:
            self.search_input.setText(ticker)

    def _on_fx_pill_clicked(self, idx: int) -> None:
        try:
            ccy = self._fx_pills[idx].currency
        except IndexError:
            return
        if not ccy:
            return
        if self._filter_state.fx_currency == ccy:
            self._filter_state.fx_currency = None
        else:
            self._filter_state.fx_currency = ccy
        self._apply_filters()

    def _has_active_fx_universe(self) -> bool:
        """True when Currencies is enabled and at least one FX pair can appear."""
        if AssetCategory.CURRENCIES not in self._filter_state.enabled_categories:
            return False
        pinned = self._filter_state.pinned_groups.get(AssetCategory.CURRENCIES)
        for item in self._all_items:
            if item.category is not AssetCategory.CURRENCIES:
                continue
            if self._filter_state.watch_only and item.id not in self._filter_state.watchlist:
                continue
            if pinned is not None:
                if item.group != pinned:
                    continue
            elif item.group in self._filter_state.excluded_groups:
                continue
            return True
        return False

    def _update_fx_strength(self) -> None:
        tf = self._filter_state.timeframe
        if self._has_active_fx_universe():
            ranking = compute_fx_strength(self._all_items, tf)
        else:
            ranking = []
        self._fx_ranking = ranking
        self._fx_has_data = bool(ranking)
        self._fx_title_lbl.setText(f"FX · {tf.value}")

        max_abs = max((abs(score) for _, score in ranking), default=0.0)
        is_flat = max_abs <= 1e-6
        active_ccy = (self._filter_state.fx_currency or "").strip().upper()
        n = len(ranking)

        for idx, pill in enumerate(self._fx_pills):
            if idx < n:
                ccy, score = ranking[idx]
                ratio = (abs(score) / max_abs) if not is_flat else 0.0
                r, g, b = change_to_rgb(score, AssetCategory.CURRENCIES, tf)
                pill.set_strength(ccy, score, ratio, QColor(r, g, b))
                pill.blockSignals(True)
                pill.setChecked(active_ccy == ccy)
                pill.blockSignals(False)
                full_name = G8_CURRENCY_NAMES.get(ccy, ccy)
                if is_flat:
                    rank_lbl = "Flat (0.00%)"
                elif idx == 0:
                    rank_lbl = f"Strongest (#1 of {n})"
                elif idx == n - 1:
                    rank_lbl = f"Weakest (#{n} of {n})"
                else:
                    rank_lbl = f"#{idx + 1} of {n}"
                pill.setToolTip(
                    f"{full_name} ({ccy}) — {rank_lbl}\n"
                    f"Avg {tf.value} vs G8 peers: {format_pct(score)}\n"
                    f"Click to isolate {ccy} forex pairs (click again to clear)"
                )
                pill.setVisible(True)
            else:
                pill.currency = ""
                pill.blockSignals(True)
                pill.setChecked(False)
                pill.blockSignals(False)
                pill.setVisible(False)

        self._update_responsive_chrome()

    def _update_movers(self, visible: list[AssetItem]) -> None:
        gainers, losers = compute_top_movers(visible, self._filter_state.timeframe, n=5)
        for kind, movers in (("gain", gainers), ("lose", losers)):
            btns = self._movers_rows[kind]
            tickers: list[str] = []
            for btn, item in zip(btns, movers):
                pct = item.pct_for(self._filter_state.timeframe)
                btn.setText(f"{item.ticker}  {format_pct(pct)}")
                btn.setVisible(True)
                tickers.append(item.ticker)
            for btn in btns[len(movers):]:
                btn.setVisible(False)
            self._mover_tickers[kind] = tickers

    def _on_category_health(self, health: dict) -> None:
        for cat, dot in self._category_dots.items():
            if cat not in self._filter_state.enabled_categories:
                state = "off"
            else:
                h = health.get(cat)
                if h is None:
                    state = "stale"  # no report yet (startup or cooldown)
                elif h.rate_limited_status is not None or not h.ok:
                    state = "error"
                elif h.stale:
                    state = "stale"
                else:
                    state = "live"
            if self._category_dot_state.get(cat) != state:
                self._category_dot_state[cat] = state
                dot.setStyleSheet(self._DOT_STYLES[state])
                dot.setToolTip(self._DOT_TOOLTIPS[state])

    def _on_startup_progress(self, opened: int, total: int) -> None:
        self.canvas.set_loading_progress(opened, total)

    def _on_pin_toggled(self, category: AssetCategory, group: str) -> None:
        toggle_pinned_group(self._filter_state, category, group)
        self.canvas.set_pinned_groups(self._filter_state.pinned_groups)
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _on_asset_activated(self, item: AssetItem) -> None:
        """Open the asset's Trading Economics page in the default browser."""
        url = asset_page_url(item)
        if not url:
            # The source page exposed no link for this asset; nothing to open.
            self.status_label.setText(f"No page available for {item.ticker}")
            return
        QDesktopServices.openUrl(QUrl(url))
        self.status_label.setText(f"Opened {item.ticker} on Trading Economics")

    def _toggle_watch(self, item: AssetItem) -> None:
        """Star or unstar an asset (Ctrl+click on its tile)."""
        if item.id in self._filter_state.watchlist:
            self._filter_state.watchlist.discard(item.id)
            self.status_label.setText(f"Unstarred {item.ticker}")
        else:
            self._filter_state.watchlist.add(item.id)
            self.status_label.setText(f"Starred {item.ticker}")
        self.canvas.set_watchlist(self._filter_state.watchlist)
        self._apply_filters()

    def _drop_dead_pins(self) -> bool:
        """Discard pins whose group is no longer present in the feed.

        A pinned group that disappears upstream (a sector renamed or
        reclassified) would otherwise hide its whole asset class permanently:
        `filter_assets` drops every item whose group differs, and the sidebar
        row and map header that could unpin it are both built from live groups,
        so neither would exist. Without this the stale pin is also re-saved on
        every close, making the blackout permanent and invisible.

        A category is only judged when this snapshot actually carries items for
        it. A live category can be missing from a snapshot for mundane reasons —
        a feed that failed or was still opening on the first poll — and treating
        that absence as "every group in it is dead" would delete a perfectly
        valid pin, then persist the loss on close. Absence of evidence is not
        evidence of absence.
        """
        if not self._filter_state.pinned_groups or not self._all_items:
            return False
        live: dict[AssetCategory, set[str]] = {}
        for item in self._all_items:
            live.setdefault(item.category, set()).add(item.group)
        stale = [
            cat
            for cat, group in self._filter_state.pinned_groups.items()
            if cat in live and group not in live[cat]
        ]
        for cat in stale:
            self._filter_state.pinned_groups.pop(cat, None)
        return bool(stale)

    def _apply_filters(self) -> None:
        # Self-heal before filtering; only possible once real data has arrived.
        if self._drop_dead_pins():
            self.canvas.set_pinned_groups(self._filter_state.pinned_groups)
            self._rebuild_group_checkboxes()
        # Clear an active FX pill filter if Currencies is now hidden by MAP FILTER
        # or Watchlist only, so non-FX tiles aren't left unexpectedly blank.
        if self._filter_state.fx_currency and not self._has_active_fx_universe():
            self._filter_state.fx_currency = None
        visible = filter_assets(self._all_items, self._filter_state)
        empty_msg = None
        if not self._filter_state.enabled_categories:
            empty_msg = "All categories hidden — enable Stocks, Indexes, Cryptos, Bonds, Currencies, or Commodities in the sidebar."
        elif not visible and self._filter_state.watch_only:
            empty_msg = (
                "Watchlist is empty — Ctrl+click a tile to star it, "
                "or turn off Watchlist only."
            )
        elif self._all_items and not visible:
            empty_msg = "No matching assets for the current filter."

        self.canvas.set_pinned_groups(self._filter_state.pinned_groups)
        # Relative colouring needs the whole market for its sector baselines,
        # not just the visible subset.
        self.canvas.set_universe(self._all_items)
        self.canvas.set_data(
            visible,
            self._filter_state.size_mode,
            self._filter_state.timeframe,
            empty_message=empty_msg,
            has_source_data=bool(self._all_items),
        )
        # After set_data, because the derived relative window is only known once
        # the canvas has recomputed. Labelling before this made the legend always
        # describe the previous render.
        self._refresh_legend_labels(self._filter_state.timeframe)

        gainers = sum(
            1 for i in visible if (i.pct_for(self._filter_state.timeframe) or 0.0) > 0.0
        )
        losers = sum(
            1 for i in visible if (i.pct_for(self._filter_state.timeframe) or 0.0) < 0.0
        )
        flat = len(visible) - gainers - losers
        has_bonds = AssetCategory.BONDS in self._filter_state.enabled_categories
        has_fx = AssetCategory.CURRENCIES in self._filter_state.enabled_categories
        if has_bonds and has_fx:
            scale_note = "  |  Bonds & FX: tighter scale"
        elif has_bonds:
            scale_note = "  |  Bonds: tighter scale"
        elif has_fx:
            scale_note = "  |  FX: tighter scale"
        else:
            scale_note = ""
        pin_note = ""
        if self._filter_state.pinned_groups:
            names = ", ".join(
                f"{g} ({c.value})"
                for c, g in sorted(
                    self._filter_state.pinned_groups.items(), key=lambda kv: kv[0].value
                )
            )
            pin_note = f"  |  Pinned: {names}"
        fx_note = (
            f"  |  FX: {self._filter_state.fx_currency}"
            if self._filter_state.fx_currency
            else ""
        )
        self.summary_label.setText(
            f"Showing {len(visible)} / {len(self._all_items)}   ▲ {gainers}   ▼ {losers}   ● {flat}{scale_note}{pin_note}{fx_note}"
        )
        self._update_movers(visible)
        self._update_fx_strength()

    def load_snapshot_for_test(self, items: list[AssetItem], status: str = "SNAPSHOT") -> None:
        self._on_snapshot(items, status)

    def _update_responsive_chrome(self) -> None:
        """Show/hide secondary topbar & bottombar elements based on map-column width."""
        left_w = (
            self._sidebar_width
            if self._sidebar_pinned
            else (0 if getattr(self, "_map_fullscreen", False) else self.collapsed_rail.width())
        )
        bar_w = max(0, self.width() - left_w)

        show_badge = (
            self._filter_state.color_mode is ColorMode.RELATIVE_SECTOR
            and bar_w >= 330
        )
        self.color_mode_badge.setVisible(show_badge)
        # Account for the VS SECTOR pill (~84px with spacing) so left-side
        # controls shed earlier instead of overlapping at narrow widths.
        eff_w = bar_w - (88 if show_badge else 0)

        self.pin_btn.setVisible(bar_w >= 230)
        self._tb_sep_right.setVisible(bar_w >= 230)
        self.search_input.setVisible(eff_w >= 375)
        self._poll_island.setVisible(eff_w >= 455)
        self.zoom_btn.setVisible(eff_w >= 535)
        self._tb_sep_left.setVisible(eff_w >= 535)
        self._status_dot.setVisible(eff_w >= 575)
        self.status_label.setVisible(eff_w >= 645)
        self._session_dot.setVisible(eff_w >= 775)
        self.session_label.setVisible(eff_w >= 835)

        self._legend.setVisible(bar_w >= 295)
        self.summary_label.setVisible(bar_w >= 430)
        self._fx_strip.setVisible(
            self._fx_has_data
            and not getattr(self, "_map_fullscreen", False)
            and bar_w >= 680
        )

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._update_responsive_chrome()
        if not self._sidebar_pinned and self.sidebar.isVisible():
            h = max(120, self._center_area.height())
            self.sidebar.setGeometry(self.sidebar.x(), 0, self._sidebar_width, h)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._save_settings()
        # Hide first so the window vanishes the instant the user clicks ✕;
        # teardown then runs with no window on screen to look frozen.
        self.hide()
        if self._vol_worker is not None:
            self._vol_worker.stop()
            if not self._vol_worker.wait(2000):
                self._vol_worker.terminate()
                self._vol_worker.wait(500)
        if self._worker is not None:
            self._worker.stop()
            if not self._worker.wait(4000):
                self._worker.force_cleanup()
                self._worker.terminate()
                self._worker.wait(1000)
        super().closeEvent(event)


def run_app(
    obscura_bin: str = "obscura",
    poll_interval: float | None = None,
    refresh_minutes: float = 45.0,
    recycle_hours: float = 6.0,
    verbose: bool = False,
    session_clock: SessionClock | None = None,
) -> int:
    app = QApplication.instance() or QApplication([])
    app.setFont(QFont(_ui_font_family(), 9))
    win = MainWindow(
        obscura_bin=obscura_bin,
        poll_interval=poll_interval,
        refresh_minutes=refresh_minutes,
        recycle_hours=recycle_hours,
        start_worker=True,
        verbose=verbose,
        session_clock=session_clock,
    )
    app.aboutToQuit.connect(win.close)
    win.show()
    return app.exec()
