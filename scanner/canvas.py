"""High-FPS interactive QPainter treemap canvas with zoom/pan, sector pins, watchlist, alerts, and Vs Sector mode."""

from __future__ import annotations

import math

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import QToolTip, QWidget

from scanner.models import (
    AssetCategory,
    AssetItem,
    ColorMode,
    SizeMode,
    Timeframe,
    asset_source_name,
    change_to_rgb,
    format_market_cap,
    format_pct,
    format_price,
)
from scanner.theme import (
    RELATIVE_COLOR_FLOOR,
    _CLR_BG,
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
    _get_cat_header_font,
    _get_grp_header_font,
    _get_pct_font,
    _get_price_font,
    _get_qcolor,
    _get_ticker_font,
)
from scanner.treemap import (
    Rect,
    TileBox,
    TreemapLayout,
    TreemapPlan,
    compute_treemap,
    layout_treemap_plan,
    prepare_treemap_plan,
)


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
        # Spatial & incremental update caches
        self._geom_key: tuple | None = None
        self._treemap_plan: TreemapPlan | None = None
        self._appearance_env: tuple | None = None
        self._tile_by_id: dict[str, TileBox] = {}
        self._tile_render_sig: list[tuple[tuple[int, int, int], str, str, bool, bool]] = []
        self._tiles_by_group: list[tuple[Rect, list[int]]] = []
        self._cached_tooltip_id: str | None = None
        self._cached_tooltip_html: str = ""
        self._last_tooltip_pos: QPointF | None = None
        self._cursor_shape: Qt.CursorShape | None = None
        self._cached_dpr: float = 1.0
        # Coalesced hover tooltip timer: hover outline paints immediately at 120+ FPS,
        # while Rich-Text HTML tooltip layout waits 35ms so rapid sweeps never stall input.
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.setInterval(35)
        self._tooltip_timer.timeout.connect(self._flush_pending_tooltip)
        self._pending_tooltip: tuple[QPoint, str, object] | None = None
        self._tooltip_visible: bool = False

    def set_data(
        self,
        items: list[AssetItem],
        size_mode: SizeMode,
        timeframe: Timeframe,
        empty_message: str | None = None,
        has_source_data: bool = False,
        *,
        universe: list[AssetItem] | None = None,
        pinned_groups: dict[AssetCategory, str] | None = None,
        watchlist: set[str] | None = None,
        color_mode: ColorMode | None = None,
    ) -> None:
        self._items = items
        self._size_mode = size_mode
        self._timeframe = timeframe
        if universe is not None:
            self._universe = universe
        if pinned_groups is not None:
            self._pinned_groups = dict(pinned_groups)
        if watchlist is not None and watchlist != self._watchlist:
            self._watchlist = set(watchlist)
        if color_mode is not None:
            self._color_mode = color_mode
        if empty_message is not None:
            self._status_overlay = empty_message
        if items or has_source_data:
            if self._loading:
                self.set_loading(False)
            self._loading_progress = None
        self._recompute()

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

    def _build_spatial_index(self) -> None:
        """Index tiles by ID (O(1) hover ring) and by group bounding rect (fast hit-test)."""
        tile_by_id: dict[str, TileBox] = {}
        by_group_idxs: dict[tuple[AssetCategory, str], list[int]] = {}
        for idx, tb in enumerate(self._layout.tiles):
            it = tb.item
            tile_by_id[it.id] = tb
            by_group_idxs.setdefault((it.category, it.group or it.category.value), []).append(idx)
        self._tile_by_id = tile_by_id
        self._tiles_by_group = [
            (gbox.rect, by_group_idxs.get((gbox.category, gbox.title), []))
            for gbox in self._layout.groups
        ]

    def _geometry_key(self) -> tuple:
        sm = self._size_mode
        pins = tuple(sorted((c.value, g) for c, g in self._pinned_groups.items()))
        if sm is SizeMode.EQUAL:
            item_sig = tuple((it.id, it.category, it.group) for it in self._items)
        elif sm is SizeMode.DOLLAR_VOLUME:
            item_sig = tuple(
                (it.id, it.category, it.group, it.dollar_volume, it.market_cap)
                for it in self._items
            )
        else:
            item_sig = tuple(
                (it.id, it.category, it.group, it.market_cap) for it in self._items
            )
        return (self.width(), self.height(), sm, pins, item_sig)

    def _settled_viewport_key(self) -> tuple[int, int, int, int, int, int]:
        return (
            int(round(self._zoom * 1000)),
            int(round(self._pan_x * 10)),
            int(round(self._pan_y * 10)),
            self.width(),
            self.height(),
            self._layout_version,
        )

    def _recompute_geometry_only(self) -> None:
        """Fast resize path: reuse pre-sorted TreemapPlan and existing tile appearance."""
        if not self._items:
            self._geom_key = None
            self._treemap_plan = None
            self._layout = TreemapLayout([], [], [])
            self._tile_cache = []
            self._tile_render_sig = []
            self._tile_by_id = {}
            self._tiles_by_group = []
            self._settled_key = None
            self.update()
            return

        if (
            self._treemap_plan is None
            or not self._tile_cache
            or len(self._tile_cache) != len(self._items)
        ):
            self._recompute()
            return

        w = self.width()
        h = self.height()
        if self._geom_key is not None and self._geom_key[0] == w and self._geom_key[1] == h:
            return

        new_layout = layout_treemap_plan(self._treemap_plan, float(w), float(h))
        new_tiles = new_layout.tiles
        old_cache = self._tile_cache

        # Rebind latest live AssetItem objects from old_cache onto the newly
        # squarified Rects (because _treemap_plan is geometry-only and may hold
        # earlier AssetItem instances after live price/pct ticks).
        if len(new_tiles) == len(old_cache) and (
            not new_tiles or new_tiles[0].item.id == old_cache[0][0].item.id
        ):
            fresh_tiles: list[TileBox] = []
            new_cache: list[tuple[TileBox, QColor, str, str]] = []
            for tb, (old_tb, clr, pct_txt, price_txt) in zip(new_tiles, old_cache):
                ftb = TileBox(item=old_tb.item, rect=tb.rect)
                fresh_tiles.append(ftb)
                new_cache.append((ftb, clr, pct_txt, price_txt))
            new_layout = TreemapLayout(
                categories=new_layout.categories,
                groups=new_layout.groups,
                tiles=fresh_tiles,
            )
            # _tile_render_sig order is identical — no rebuild needed!
        else:
            old_appearance = {
                tb.item.id: (tb.item, clr, pct_txt, price_txt)
                for tb, clr, pct_txt, price_txt in old_cache
            }
            old_sigs = {
                tb.item.id: sig
                for (tb, _, _, _), sig in zip(old_cache, self._tile_render_sig)
            }
            fresh_tiles = []
            new_cache = []
            new_sigs = []
            for tb in new_tiles:
                iid = tb.item.id
                app = old_appearance.get(iid)
                if app is None:
                    self._geom_key = None
                    self._recompute()
                    return
                ftb = TileBox(item=app[0], rect=tb.rect)
                fresh_tiles.append(ftb)
                new_cache.append((ftb, app[1], app[2], app[3]))
                new_sigs.append(old_sigs[iid])
            new_layout = TreemapLayout(
                categories=new_layout.categories,
                groups=new_layout.groups,
                tiles=fresh_tiles,
            )
            self._tile_render_sig = new_sigs

        self._layout = new_layout
        if self._geom_key is not None:
            self._geom_key = (w, h, self._geom_key[2], self._geom_key[3], self._geom_key[4])
        self._build_spatial_index()
        self._tile_cache = new_cache
        self._layout_version += 1
        self._settled_key = None
        self._last_hit_pos = None
        self._target_pan_x, self._target_pan_y = self._clamp_pan(
            self._target_pan_x, self._target_pan_y, self._target_zoom
        )
        self._pan_x, self._pan_y = self._clamp_pan(self._pan_x, self._pan_y, self._zoom)
        self.update()

    def _recompute(self) -> None:
        new_gkey = self._geometry_key()
        same_geom = (
            new_gkey == self._geom_key
            and len(self._layout.tiles) == len(self._items)
            and bool(self._items)
        )

        tf = self._timeframe
        threshold = self._alert_threshold
        color_mode = self._color_mode
        watchlist = self._watchlist
        env = (tf, threshold, color_mode, frozenset(watchlist))

        # Ultra-fast incremental path: geometry + mode/timeframe/watchlist unchanged in PERCENT mode.
        # Unchanged immutable AssetItem objects skip change_to_rgb / format_pct / format_price completely!
        if (
            same_geom
            and env == self._appearance_env
            and color_mode is ColorMode.PERCENT
            and len(self._tile_cache) == len(self._items)
        ):
            items_by_id = {it.id: it for it in self._items}
            tiles = self._layout.tiles
            cache = self._tile_cache
            sigs = self._tile_render_sig
            tile_by_id = self._tile_by_id
            alert_ids = self._alert_ids
            dirty: list[int] = []
            for idx, (old_tb, _, _, _) in enumerate(cache):
                old_item = old_tb.item
                iid = old_item.id
                new_item = items_by_id[iid]
                if new_item is old_item:
                    continue
                new_tb = TileBox(item=new_item, rect=old_tb.rect)
                tiles[idx] = new_tb
                tile_by_id[iid] = new_tb
                pct = new_item.pct_for(tf)
                rgb = change_to_rgb(pct, new_item.category, tf, scale=None)
                pct_txt = format_pct(pct)
                if new_item.price is not None:
                    unit = "%" if new_item.category is AssetCategory.BONDS else ""
                    price_txt = format_price(new_item.price, new_item.category, new_item.ticker) + unit
                else:
                    price_txt = ""
                is_alert = threshold is not None and pct is not None and abs(pct) >= threshold
                if is_alert:
                    alert_ids.add(iid)
                else:
                    alert_ids.discard(iid)
                is_star = iid in watchlist
                new_sig = (rgb, pct_txt, price_txt, is_star, is_alert)
                cache[idx] = (new_tb, _get_qcolor(rgb[0], rgb[1], rgb[2]), pct_txt, price_txt)
                if new_sig != sigs[idx]:
                    sigs[idx] = new_sig
                    dirty.append(idx)

            if not dirty:
                return
            self._cached_tooltip_id = None
            if (
                len(dirty) <= 48
                and self._settled_pixmap is not None
                and self._settled_key == self._settled_viewport_key()
                and not (self._anim_timer.isActive() or self._drag_active)
            ):
                self._patch_settled_tiles(dirty)
                return
            self._layout_version += 1
            self._settled_key = None
            self._last_hit_pos = None
            self.update()
            return

        if same_geom:
            # Reuse existing squarified rects — re-bind latest AssetItem objects only.
            items_by_id = {it.id: it for it in self._items}
            new_tiles = [
                TileBox(item=items_by_id[tb.item.id], rect=tb.rect)
                for tb in self._layout.tiles
            ]
            self._layout = TreemapLayout(
                categories=self._layout.categories,
                groups=self._layout.groups,
                tiles=new_tiles,
            )
            self._build_spatial_index()
        else:
            if not self._items or self.width() <= 1 or self.height() <= 1:
                self._treemap_plan = None
                self._layout = TreemapLayout([], [], [])
            else:
                plan = prepare_treemap_plan(
                    self._items, self._size_mode, pinned_groups=self._pinned_groups
                )
                self._treemap_plan = plan
                self._layout = layout_treemap_plan(plan, float(self.width()), float(self.height()))
            self._geom_key = new_gkey
            self._build_spatial_index()

        averages = (
            self._sector_averages()
            if color_mode is ColorMode.RELATIVE_SECTOR
            else {}
        )
        scale: float | None = None
        if color_mode is ColorMode.RELATIVE_SECTOR:
            spread = 0.0
            for tb in self._layout.tiles:
                rel = self._relative_pct(
                    tb.item, tb.item.pct_for(tf), averages
                )
                if rel is not None and math.isfinite(rel):
                    a = abs(rel)
                    if a > spread:
                        spread = a
            scale = max(RELATIVE_COLOR_FLOOR, spread)
        self._last_relative_scale = scale if color_mode is ColorMode.RELATIVE_SECTOR else None

        alert_ids = set()
        cache = []
        sigs = []
        for tb in self._layout.tiles:
            item = tb.item
            pct = item.pct_for(tf)
            fill_pct = pct
            if color_mode is ColorMode.RELATIVE_SECTOR:
                fill_pct = self._relative_pct(item, pct, averages)
            rgb = change_to_rgb(fill_pct, item.category, tf, scale=scale)
            pct_txt = format_pct(pct)
            if item.price is not None:
                unit = "%" if item.category is AssetCategory.BONDS else ""
                price_txt = format_price(item.price, item.category, item.ticker) + unit
            else:
                price_txt = ""
            is_alert = threshold is not None and pct is not None and abs(pct) >= threshold
            if is_alert:
                alert_ids.add(item.id)
            is_star = item.id in watchlist
            cache.append((tb, _get_qcolor(rgb[0], rgb[1], rgb[2]), pct_txt, price_txt))
            sigs.append((rgb, pct_txt, price_txt, is_star, is_alert))

        prev_sigs = self._tile_render_sig
        self._alert_ids = alert_ids
        self._tile_cache = cache
        self._tile_render_sig = sigs
        self._appearance_env = env
        # Invalidate tooltip cache if the hovered item's data changed
        self._cached_tooltip_id = None

        if same_geom and len(prev_sigs) == len(sigs):
            dirty = [i for i, (a, b) in enumerate(zip(prev_sigs, sigs)) if a != b]
            if not dirty:
                # Zero tiles visually changed: skip repaint & preserve settled pixmap!
                return
            if (
                len(dirty) <= 48
                and self._settled_pixmap is not None
                and self._settled_key == self._settled_viewport_key()
                and not (self._anim_timer.isActive() or self._drag_active)
            ):
                # Patch ONLY the dirty tiles directly onto the cached settled pixmap!
                self._patch_settled_tiles(dirty)
                return

        self._layout_version += 1
        self._settled_key = None
        self._last_hit_pos = None

        self._target_pan_x, self._target_pan_y = self._clamp_pan(
            self._target_pan_x, self._target_pan_y, self._target_zoom
        )
        self._pan_x, self._pan_y = self._clamp_pan(self._pan_x, self._pan_y, self._zoom)
        self.update()

    def _patch_settled_tiles(self, dirty_indices: list[int]) -> None:
        """Incremental update: repaint only changed tiles onto the existing settled pixmap."""
        pm = self._settled_pixmap
        if pm is None:
            return
        cw = float(self.width())
        ch = float(self.height())
        z = self._zoom
        px = self._pan_x
        py = self._pan_y
        vp = QPainter(pm)
        vp.setBrush(Qt.BrushStyle.NoBrush)
        align_center = Qt.AlignmentFlag.AlignCenter
        pstate: list[object] = [None, None]
        dirty_rect: QRect | None = None
        for idx in dirty_indices:
            tb, fill_color, pct_txt, price_txt = self._tile_cache[idx]
            r = tb.rect
            tw = r.w * z
            th = r.h * z
            if tw < 1.0 or th < 1.0:
                continue
            tx = r.x * z - px
            ty = r.y * z - py
            if tx + tw < 0 or tx > cw or ty + th < 0 or ty > ch:
                continue
            # Clear the tile's outer bounds with _CLR_BG so removed alert rings / seams are clean
            ix1 = round(tx)
            iy1 = round(ty)
            ix2 = round(tx + tw)
            iy2 = round(ty + th)
            vp.fillRect(ix1, iy1, max(1, ix2 - ix1), max(1, iy2 - iy1), _CLR_BG)
            self._paint_single_tile(
                vp, tb, fill_color, pct_txt, price_txt, tx, ty, tw, th, False, align_center, pstate
            )
            tr = QRect(ix1 - 2, iy1 - 2, max(1, ix2 - ix1) + 5, max(1, iy2 - iy1) + 5)
            dirty_rect = tr if dirty_rect is None else dirty_rect.united(tr)
        vp.end()
        if dirty_rect is not None:
            self.update(dirty_rect)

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
        self._recompute_geometry_only()

    def _hit_test(self, pos: QPointF) -> TileBox | None:
        z = self._zoom
        lx = (pos.x() + self._pan_x) / z
        ly = (pos.y() + self._pan_y) / z
        tiles = self._layout.tiles
        for grect, gidxs in self._tiles_by_group:
            if grect.x <= lx <= grect.x + grect.w and grect.y <= ly <= grect.y + grect.h:
                for idx in gidxs:
                    tb = tiles[idx]
                    r = tb.rect
                    if r.x <= lx <= r.x + r.w and r.y <= ly <= r.y + r.h:
                        return tb
        return None

    def _group_header_at(self, pos: QPointF) -> tuple[AssetCategory, str, QRectF] | None:
        """Return the group whose header band contains ``pos`` in view space."""
        z = self._zoom
        lx = (pos.x() + self._pan_x) / z
        ly = (pos.y() + self._pan_y) / z
        for gbox in self._layout.groups:
            hr = gbox.header_rect
            if hr.h <= 0.0:
                continue
            if hr.x <= lx <= hr.x + hr.w and hr.y <= ly <= hr.y + hr.h:
                return (
                    gbox.category,
                    gbox.title,
                    QRectF(hr.x * z - self._pan_x, hr.y * z - self._pan_y, hr.w * z, hr.h * z),
                )
        return None

    def _set_cursor_if_needed(self, shape: Qt.CursorShape | None) -> None:
        if shape is self._cursor_shape:
            return
        self._cursor_shape = shape
        if shape is None:
            self.unsetCursor()
        else:
            self.setCursor(shape)

    def _tile_view_dirty_rect(self, item_id: str | None) -> QRect | None:
        if item_id is None:
            return None
        tb = self._tile_by_id.get(item_id)
        if tb is None:
            return None
        z = self._zoom
        r = tb.rect
        return QRect(
            int(r.x * z - self._pan_x) - 3,
            int(r.y * z - self._pan_y) - 3,
            int(r.w * z) + 7,
            int(r.h * z) + 7,
        )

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

    def _schedule_tooltip(self, gpos: QPoint, kind: str, target: object) -> None:
        self._pending_tooltip = (gpos, kind, target)
        self._tooltip_timer.start()

    def _hide_tooltip_now(self) -> None:
        self._tooltip_timer.stop()
        self._pending_tooltip = None
        if self._tooltip_visible:
            self._tooltip_visible = False
            QToolTip.hideText()

    def _flush_pending_tooltip(self) -> None:
        pending = self._pending_tooltip
        self._pending_tooltip = None
        if pending is None or self._drag_active or not self.isVisible():
            return
        gpos, kind, target = pending
        if kind == "header":
            cat, grp = target  # type: ignore[misc]
            pinned = self._pinned_groups.get(cat) == grp
            html = (
                ("Unpin " if pinned else "Pin only ")
                + f"<b>{grp}</b>"
                + ("" if pinned else f" in {cat.display_name}")
            )
            QToolTip.showText(gpos, html, self)
            self._tooltip_visible = True
            return
        iid = str(target)
        tb = self._tile_by_id.get(iid)
        if tb is None:
            self._hide_tooltip_now()
            return
        if self._cached_tooltip_id != iid:
            self._cached_tooltip_id = iid
            self._cached_tooltip_html = self._format_tooltip(tb.item)
        QToolTip.showText(gpos, self._cached_tooltip_html, self)
        self._tooltip_visible = True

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
            self._hide_tooltip_now()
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
            self._set_cursor_if_needed(Qt.CursorShape.PointingHandCursor)
            self._schedule_tooltip(event.globalPosition().toPoint(), "header", new_group)
            if self._hovered_id is not None:
                old_r = self._tile_view_dirty_rect(self._hovered_id)
                self._hovered_id = None
                if old_r is not None:
                    self.update(old_r)
            super().mouseMoveEvent(event)
            return
        self._set_cursor_if_needed(None)

        hit = self._hit_test(pos)
        new_id = hit.item.id if hit else None
        if new_id != self._hovered_id:
            old_r = self._tile_view_dirty_rect(self._hovered_id)
            self._hovered_id = new_id
            new_r = self._tile_view_dirty_rect(new_id)
            if old_r is not None and new_r is not None:
                self.update(old_r.united(new_r))
            elif new_r is not None:
                self.update(new_r)
            elif old_r is not None:
                self.update(old_r)
            if hit is not None:
                self._last_tooltip_pos = QPointF(pos)
                self._schedule_tooltip(event.globalPosition().toPoint(), "tile", new_id)
            else:
                self._last_tooltip_pos = None
                self._hide_tooltip_now()
        elif hit is not None:
            # Same tile: only reposition tooltip if cursor moved >= 8px.
            if (
                self._last_tooltip_pos is None
                or (pos - self._last_tooltip_pos).manhattanLength() >= 8.0
            ):
                self._last_tooltip_pos = QPointF(pos)
                self._schedule_tooltip(event.globalPosition().toPoint(), "tile", new_id)
        super().mouseMoveEvent(event)

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._hide_tooltip_now()
        super().hideEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        dirty = self._tile_view_dirty_rect(self._hovered_id)
        had_group = self._hovered_group is not None
        self._hovered_id = None
        self._hovered_group = None
        self._last_tooltip_pos = None
        self._set_cursor_if_needed(None)
        if had_group:
            self.update()
        elif dirty is not None:
            self.update(dirty)
        self._hide_tooltip_now()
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
                self._set_cursor_if_needed(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag_active:
            self._drag_active = False
            self._drag_last_pos = None
            self._set_cursor_if_needed(None)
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
            f"<span style='color:#9aa6bd'>{item.category.display_name} · {item.group}"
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
                f"<span style='color:#6f7a8d'>Double-click to open on {asset_source_name(item)}</span>"
            )
        return "<br>".join(lines)

    def set_session_note(self, note: str) -> None:
        """Explain frozen stock values in the tooltip; empty string clears it."""
        if note != self._session_note:
            self._session_note = note
            self._cached_tooltip_id = None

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

        if not self._tile_cache:
            painter.fillRect(self.rect(), _CLR_BG)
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
            painter.fillRect(self.rect(), _CLR_BG)
            self._paint_vector(painter, cw, ch, z, px, py, interacting=True)
            self._paint_pin_accordances(painter, cw, ch)
            self._paint_toast(painter, cw, ch)
            return

        # Settled state: reuse exact viewport QPixmap (and recycle backing store
        # when pixel dimensions & DPR are unchanged to avoid 15-30MB reallocations).
        key = self._settled_viewport_key()
        if self._settled_pixmap is None or self._settled_key != key:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            pw = max(1, int(round(cw * dpr)))
            ph = max(1, int(round(ch * dpr)))
            pm = self._settled_pixmap
            if (
                pm is None
                or pm.width() != pw
                or pm.height() != ph
                or abs(float(pm.devicePixelRatio()) - dpr) > 1e-3
            ):
                pm = QPixmap(pw, ph)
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

        # Blit only the dirty event region from the opaque settled pixmap
        er = event.rect()
        dpr = max(1.0, float(self._settled_pixmap.devicePixelRatio()))
        if er == self.rect():
            painter.drawPixmap(0, 0, self._settled_pixmap)
        else:
            src = QRectF(er.x() * dpr, er.y() * dpr, er.width() * dpr, er.height() * dpr)
            painter.drawPixmap(QRectF(er), self._settled_pixmap, src)

        self._paint_pin_accordances(painter, cw, ch)
        self._paint_toast(painter, cw, ch)

        if self._hovered_id is not None:
            tb = self._tile_by_id.get(self._hovered_id)
            if tb is not None:
                r = tb.rect
                hr = QRectF(r.x * z - px, r.y * z - py, r.w * z, r.h * z)
                painter.setPen(_PEN_HOVER)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(
                    QRectF(
                        hr.x() + 0.5,
                        hr.y() + 0.5,
                        max(0.0, hr.width() - 1.0),
                        max(0.0, hr.height() - 1.0),
                    )
                )



    def _paint_pin_accordances(
        self, painter: QPainter, cw: float, ch: float
    ) -> None:
        """Draw sector-header pin buttons.

        Kept out of _paint_vector because that output is cached in the settled
        pixmap, and hover state is not part of the cache key — a pin drawn there
        would never appear until the map relaid out. Drawn live, like the tile
        hover ring.
        """
        if not self._layout.groups or (
            not self._pinned_groups and self._hovered_group is None
        ):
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

    def _paint_single_tile(
        self,
        painter: QPainter,
        tb: TileBox,
        fill_color: QColor,
        pct_txt: str,
        price_txt: str,
        tx: float,
        ty: float,
        tw: float,
        th: float,
        interacting: bool,
        align_center: Qt.AlignmentFlag,
        pstate: list[object] | None = None,
    ) -> None:
        # Seamless 1px #1c1f26 grid via inset solid fillRect on _CLR_BG (#1c1f26)
        # backdrop — eliminates 700 slow stroked drawRect() + setPen() calls/frame.
        if interacting:
            painter.fillRect(
                QRectF(
                    tx + 0.5,
                    ty + 0.5,
                    tw - 1.0 if tw > 1.5 else tw,
                    th - 1.0 if th > 1.5 else th,
                ),
                fill_color,
            )
        else:
            ix1 = round(tx)
            iy1 = round(ty)
            ix2 = round(tx + tw)
            iy2 = round(ty + th)
            rw = ix2 - ix1
            rh = iy2 - iy1
            if rw >= 2:
                fx = ix1 + 1
                fw = rw - 1
            else:
                fx = ix1
                fw = 1 if rw < 1 else rw
            if rh >= 2:
                fy = iy1 + 1
                fh = rh - 1
            else:
                fy = iy1
                fh = 1 if rh < 1 else rh
            painter.fillRect(fx, fy, fw, fh, fill_color)

        iid = tb.item.id
        if self._watchlist and iid in self._watchlist and tw >= 16 and th >= 13:
            star_pt = max(7, min(12, int(min(tw, th) * 0.22)))
            star_font = _get_ticker_font(star_pt)[0]
            painter.setFont(star_font)
            painter.setPen(_CLR_STAR)
            if pstate is not None:
                pstate[0] = star_font
                pstate[1] = _CLR_STAR
            painter.drawText(
                QRectF(tx + 1.5, ty + 0.5, star_pt * 1.7, star_pt * 1.7),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
                "\u2605",
            )

        if self._alert_ids and iid in self._alert_ids and tw >= 6 and th >= 6:
            painter.setPen(_PEN_ALERT)
            if pstate is not None:
                pstate[1] = _PEN_ALERT
            inset = 1.5
            painter.drawRect(
                QRectF(
                    tx + inset,
                    ty + inset,
                    max(0.0, tw - inset * 2),
                    max(0.0, th - inset * 2),
                )
            )

        # Source badge: a faint "Y!" in the top-right corner marks a quote that
        # came from Yahoo Finance rather than Trading Economics, so a fallback
        # figure can never be mistaken for a TE one. TE items carry
        # no badge at all, which keeps the default map visually unchanged.
        if tb.item.source == "Yahoo" and tw >= 26 and th >= 18:
            badge_pt = max(7, min(11, int(min(tw, th) * 0.17)))
            badge_font = _get_ticker_font(badge_pt)[0]
            painter.setFont(badge_font)
            painter.setPen(QColor(255, 255, 255, 120))
            if pstate is not None:
                pstate[0] = badge_font
                pstate[1] = None
            badge_box = QRectF(
                tx + tw - badge_pt * 2.4 - 2.0,
                ty + 1.0,
                badge_pt * 2.4,
                badge_pt * 1.7,
            )
            painter.drawText(
                badge_box,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop,
                "Y!",
            )

        if tw >= 24 and th >= 14:
            self._draw_tile_text_fast(
                painter,
                tb.item.ticker,
                tx,
                ty,
                tw,
                th,
                pct_txt,
                price_txt,
                interacting,
                align_center,
                pstate,
            )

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
        self._cached_dpr = max(1.0, float(self.devicePixelRatioF()))
        # 1. Category headers (backdrop already filled with _CLR_BG == _CLR_CAT_BG)
        cat_pt = max(8, min(12, int(7 * z)))
        cat_font, cat_fm = _get_cat_header_font(cat_pt)
        painter.setFont(cat_font)
        painter.setPen(_CLR_CAT_TXT)
        elide_right = Qt.TextElideMode.ElideRight
        align_left = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        for cbox in self._layout.categories:
            hr = cbox.header_rect
            if hr.h <= 0.0:
                continue
            hx = hr.x * z - px
            hy = hr.y * z - py
            hw = hr.w * z
            hh = hr.h * z
            if hx + hw < 0 or hx > cw or hy + hh < 0 or hy > ch:
                continue
            painter.fillRect(QRectF(hx, hy, hw, hh), _CLR_CAT_HDR)
            txt = cbox.category.display_name.upper()
            if not interacting:
                txt = cat_fm.elidedText(txt, elide_right, max(10, int(hw - 8)))
            painter.drawText(QRectF(hx + 6.0, hy, hw - 10.0, hh), align_left, txt)

        # 2. Sector/Region group headers
        grp_pt = max(8, min(11, int(7 * z)))
        grp_font, grp_fm = _get_grp_header_font(grp_pt)
        painter.setFont(grp_font)
        painter.setPen(_CLR_GRP_TXT)
        for gbox in self._layout.groups:
            hr = gbox.header_rect
            if hr.h <= 0.0:
                continue
            hx = hr.x * z - px
            hy = hr.y * z - py
            hw = hr.w * z
            hh = hr.h * z
            if hx + hw < 0 or hx > cw or hy + hh < 0 or hy > ch:
                continue
            painter.fillRect(QRectF(hx, hy, hw, hh), _CLR_GRP_HDR)
            txt = gbox.title.upper()
            if not interacting:
                txt = grp_fm.elidedText(txt, elide_right, max(8, int(hw - 6)))
            painter.drawText(QRectF(hx + 4.0, hy, hw - 7.0, hh), align_left, txt)

        # 3. Asset tiles: hoist NoBrush & SmoothPixmapTransform once outside loop,
        #    and track active (font, pen) to skip redundant C++ state switches.
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if interacting:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        align_center = Qt.AlignmentFlag.AlignCenter
        pstate: list[object] = [grp_font, _CLR_GRP_TXT]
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
            self._paint_single_tile(
                painter,
                tb,
                fill_color,
                pct_txt,
                price_txt,
                tx,
                ty,
                tw,
                th,
                interacting,
                align_center,
                pstate,
            )

    def _draw_tile_text_fast(
        self,
        painter: QPainter,
        ticker: str,
        tx: float,
        ty: float,
        w: float,
        h: float,
        pct_txt: str,
        price_txt: str,
        interacting: bool,
        align_center: Qt.AlignmentFlag,
        pstate: list[object] | None = None,
    ) -> None:
        if interacting:
            self._blit_cached_label(painter, ticker, QRectF(tx, ty, w, h), pct_txt, price_txt)
            return

        show_pct = w >= 40 and h >= 26
        show_price = show_pct and w >= 86 and h >= 54 and bool(price_txt)
        rows = 3 if show_price else (2 if show_pct else 1)

        avail_h = h - 2.0 if h > 3.0 else 1.0
        slot_h = avail_h / rows
        t1 = w / 4.6
        t2 = slot_h / 1.35
        base_pt = int(t1 if t1 < t2 else t2)
        if base_pt < 7:
            base_pt = 7
        elif base_pt > 30:
            base_pt = 30

        ticker_font, ticker_txt = _fit_ticker_font(ticker, base_pt, w - 6.0 if w > 10.0 else 4.0)
        eff_pt = ticker_font.pointSize()
        if base_pt < eff_pt:
            eff_pt = base_pt
        draw_shadow = eff_pt >= 11

        if not show_pct:
            if pstate is None or pstate[0] is not ticker_font:
                painter.setFont(ticker_font)
                if pstate is not None:
                    pstate[0] = ticker_font
            rx = tx + 2.0
            ry = ty + 1.0
            rw = w - 4.0
            rh = h - 2.0
            if draw_shadow:
                if pstate is None or pstate[1] is not _CLR_SHADOW:
                    painter.setPen(_CLR_SHADOW)
                    if pstate is not None:
                        pstate[1] = _CLR_SHADOW
                painter.drawText(QRectF(rx + 1.0, ry + 1.0, rw, rh), align_center, ticker_txt)
            if pstate is None or pstate[1] is not _CLR_WHITE:
                painter.setPen(_CLR_WHITE)
                if pstate is not None:
                    pstate[1] = _CLR_WHITE
            painter.drawText(QRectF(rx, ry, rw, rh), align_center, ticker_txt)
            return

        pct_pt = int(eff_pt * 0.80)
        if pct_pt < 7:
            pct_pt = 7
        elif pct_pt > 20:
            pct_pt = 20
        pct_font = _get_pct_font(pct_pt)
        x_l = tx + 2.0
        inner_w = w - 4.0
        top_y = ty + 1.0

        if show_price:
            pr_pt = int(eff_pt * 0.48)
            if pr_pt < 6:
                pr_pt = 6
            elif pr_pt > 12:
                pr_pt = 12
            price_font = _get_price_font(pr_pt)
            t_h = avail_h * 0.38
            p_h = avail_h * 0.34
            pr_h = avail_h * 0.28

            if pstate is None or pstate[0] is not ticker_font:
                painter.setFont(ticker_font)
                if pstate is not None:
                    pstate[0] = ticker_font
            if draw_shadow:
                if pstate is None or pstate[1] is not _CLR_SHADOW:
                    painter.setPen(_CLR_SHADOW)
                    if pstate is not None:
                        pstate[1] = _CLR_SHADOW
                painter.drawText(QRectF(x_l + 1.0, top_y + 1.0, inner_w, t_h), align_center, ticker_txt)
            if pstate is None or pstate[1] is not _CLR_WHITE:
                painter.setPen(_CLR_WHITE)
                if pstate is not None:
                    pstate[1] = _CLR_WHITE
            painter.drawText(QRectF(x_l, top_y, inner_w, t_h), align_center, ticker_txt)

            if pstate is None or pstate[0] is not pct_font:
                painter.setFont(pct_font)
                if pstate is not None:
                    pstate[0] = pct_font
            y2 = top_y + t_h
            if draw_shadow:
                if pstate is None or pstate[1] is not _CLR_SHADOW:
                    painter.setPen(_CLR_SHADOW)
                    if pstate is not None:
                        pstate[1] = _CLR_SHADOW
                painter.drawText(QRectF(x_l + 1.0, y2 + 1.0, inner_w, p_h), align_center, pct_txt)
            if pstate is None or pstate[1] is not _CLR_PCT_TXT:
                painter.setPen(_CLR_PCT_TXT)
                if pstate is not None:
                    pstate[1] = _CLR_PCT_TXT
            painter.drawText(QRectF(x_l, y2, inner_w, p_h), align_center, pct_txt)

            if pstate is None or pstate[0] is not price_font:
                painter.setFont(price_font)
                if pstate is not None:
                    pstate[0] = price_font
            if pstate is None or pstate[1] is not _CLR_PRICE_TXT:
                painter.setPen(_CLR_PRICE_TXT)
                if pstate is not None:
                    pstate[1] = _CLR_PRICE_TXT
            painter.drawText(QRectF(x_l, y2 + p_h, inner_w, pr_h), align_center, price_txt)
        else:
            t_h = avail_h * 0.52
            p_h = avail_h * 0.48

            if pstate is None or pstate[0] is not ticker_font:
                painter.setFont(ticker_font)
                if pstate is not None:
                    pstate[0] = ticker_font
            if draw_shadow:
                if pstate is None or pstate[1] is not _CLR_SHADOW:
                    painter.setPen(_CLR_SHADOW)
                    if pstate is not None:
                        pstate[1] = _CLR_SHADOW
                painter.drawText(QRectF(x_l + 1.0, top_y + 1.0, inner_w, t_h), align_center, ticker_txt)
            if pstate is None or pstate[1] is not _CLR_WHITE:
                painter.setPen(_CLR_WHITE)
                if pstate is not None:
                    pstate[1] = _CLR_WHITE
            painter.drawText(QRectF(x_l, top_y, inner_w, t_h), align_center, ticker_txt)

            if pstate is None or pstate[0] is not pct_font:
                painter.setFont(pct_font)
                if pstate is not None:
                    pstate[0] = pct_font
            y2 = top_y + t_h
            if draw_shadow:
                if pstate is None or pstate[1] is not _CLR_SHADOW:
                    painter.setPen(_CLR_SHADOW)
                    if pstate is not None:
                        pstate[1] = _CLR_SHADOW
                painter.drawText(QRectF(x_l + 1.0, y2 + 1.0, inner_w, p_h), align_center, pct_txt)
            if pstate is None or pstate[1] is not _CLR_PCT_TXT:
                painter.setPen(_CLR_PCT_TXT)
                if pstate is not None:
                    pstate[1] = _CLR_PCT_TXT
            painter.drawText(QRectF(x_l, y2, inner_w, p_h), align_center, pct_txt)

    def _blit_cached_label(
        self,
        painter: QPainter,
        ticker: str,
        qrect: QRectF,
        pct_txt: str,
        price_txt: str,
    ) -> None:
        """Draw a tile's label, scaled continuously with the tile."""
        w = qrect.width()
        h = qrect.height()
        if w < 8 or h < 6:
            return
        # Tier-aligned geometric buckets: matches exact 1-line/2-line/3-line
        # thresholds (w: 40/86, h: 26/54) while capping max aspect stretch <=1.22x.
        if w < 40:
            bw = 34
        elif w < 62:
            bw = 52
        elif w < 86:
            bw = 72
        elif w < 126:
            bw = 104
        elif w < 180:
            bw = 150
        else:
            bw = 260

        if h < 26:
            bh = 21
        elif h < 38:
            bh = 32
        elif h < 54:
            bh = 45
        elif h < 80:
            bh = 66
        elif h < 120:
            bh = 98
        else:
            bh = 172

        key = (ticker, bw, bh, pct_txt, price_txt)
        cache = self._label_cache
        pm = cache.get(key)
        if pm is None:
            # LRU-style partial eviction (never cliff-wipe a 700-tile working set!)
            if len(cache) >= 2048:
                for old_k in list(cache.keys())[:256]:
                    cache.pop(old_k, None)
            pm = self._render_label(ticker, bw, bh, pct_txt, price_txt)
            cache[key] = pm

        source = QRectF(0.0, 0.0, float(pm.width()), float(pm.height()))
        painter.drawPixmap(qrect, pm, source)

    def _render_label(
        self, ticker: str, w: int, h: int, pct_txt: str, price_txt: str
    ) -> QPixmap:
        """Rasterise one tile label block at a fixed integer size."""
        dpr = self._cached_dpr
        pm = QPixmap(max(1, int(w * dpr)), max(1, int(h * dpr)))
        if dpr != 1.0:
            pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        align_center = Qt.AlignmentFlag.AlignCenter

        show_pct = w >= 40 and h >= 26
        show_price = show_pct and w >= 86 and h >= 54 and bool(price_txt)
        rows = 3 if show_price else (2 if show_pct else 1)
        avail_h = h - 2.0 if h > 3.0 else 1.0
        slot_h = avail_h / rows
        t1 = w / 4.6
        t2 = slot_h / 1.35
        base_pt = int(t1 if t1 < t2 else t2)
        if base_pt < 7:
            base_pt = 7
        elif base_pt > 30:
            base_pt = 30
        ticker_font, ticker_txt = _fit_ticker_font(ticker, base_pt, w - 6.0 if w > 10.0 else 4.0)

        if not show_pct:
            p.setFont(ticker_font)
            p.setPen(_CLR_WHITE)
            p.drawText(QRectF(2.0, 1.0, w - 4.0, h - 2.0), align_center, ticker_txt)
            p.end()
            return pm

        eff_pt = ticker_font.pointSize()
        if base_pt < eff_pt:
            eff_pt = base_pt
        pct_pt = int(eff_pt * 0.80)
        if pct_pt < 7:
            pct_pt = 7
        elif pct_pt > 20:
            pct_pt = 20
        pct_font = _get_pct_font(pct_pt)
        x_l, inner_w = 2.0, w - 4.0
        if show_price:
            pr_pt = int(eff_pt * 0.48)
            if pr_pt < 6:
                pr_pt = 6
            elif pr_pt > 12:
                pr_pt = 12
            price_font = _get_price_font(pr_pt)
            t_h, p_h = avail_h * 0.38, avail_h * 0.34
            p.setFont(ticker_font)
            p.setPen(_CLR_WHITE)
            p.drawText(QRectF(x_l, 1.0, inner_w, t_h), align_center, ticker_txt)
            p.setFont(pct_font)
            p.setPen(_CLR_PCT_TXT)
            p.drawText(QRectF(x_l, 1.0 + t_h, inner_w, p_h), align_center, pct_txt)
            p.setFont(price_font)
            p.setPen(_CLR_PRICE_TXT)
            p.drawText(QRectF(x_l, 1.0 + t_h + p_h, inner_w, avail_h * 0.28), align_center, price_txt)
        else:
            t_h = avail_h * 0.52
            p.setFont(ticker_font)
            p.setPen(_CLR_WHITE)
            p.drawText(QRectF(x_l, 1.0, inner_w, t_h), align_center, ticker_txt)
            p.setFont(pct_font)
            p.setPen(_CLR_PCT_TXT)
            p.drawText(QRectF(x_l, 1.0 + t_h, inner_w, avail_h * 0.48), align_center, pct_txt)
        p.end()
        return pm


