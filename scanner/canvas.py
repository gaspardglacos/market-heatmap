"""High-FPS interactive QPainter treemap canvas with zoom/pan, sector pins, watchlist, alerts, and Vs Sector mode."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import QToolTip, QWidget

from scanner.models import (
    AssetCategory,
    AssetItem,
    ColorMode,
    SizeMode,
    Timeframe,
    change_to_rgb,
    format_market_cap,
    format_pct,
    format_price,
)
from scanner.theme import (
    RELATIVE_COLOR_FLOOR,
    _CLR_BG,
    _CLR_CAT_BG,
    _CLR_CAT_HDR,
    _CLR_CAT_TXT,
    _CLR_GRP_HDR,
    _CLR_GRP_TXT,
    _CLR_PCT_TXT,
    _CLR_PRICE_TXT,
    _CLR_SHADOW,
    _CLR_STAR,
    _CLR_WHITE,
    _PEN_ALERT,
    _PEN_BORDER,
    _PEN_HOVER,
    _fit_ticker_font,
    _get_pct_font,
    _get_price_font,
    _get_ticker_font,
)
from scanner.treemap import Rect, TileBox, TreemapLayout, compute_treemap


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


