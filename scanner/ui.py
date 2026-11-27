from __future__ import annotations

import ctypes
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

if sys.platform == "win32":
    import ctypes.wintypes

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QRect, QSettings, QSize, Qt, QTimer, QUrl, QVariantAnimation
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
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
    QVBoxLayout,
    QWidget,
)

from scanner.canvas import TreemapCanvas
from scanner.intl_stocks import INTL_STOCK_CATEGORIES, convert_intl_stocks_to_usd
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
    asset_source_name,
    change_to_rgb,
    color_stops,
    compute_fx_strength,
    compute_top_movers,
    filter_assets,
    format_pct,
    toggle_pinned_group,
)
from scanner.session import (
    DEFAULT_CLOCK,
    SessionClock,
    SessionFreezer,
    SessionState,
    apply_stock_session_quotes,
    session_label,
)
from scanner.theme import (
    CATEGORY_SVGS,
    DARK_STYLESHEET as DARK_STYLESHEET,
    RELATIVE_COLOR_FLOOR as RELATIVE_COLOR_FLOOR,
    SVG_CLOCK,
    SVG_COLLAPSE,
    SVG_DOLLAR,
    SVG_EQUAL_GLOBE,
    SVG_EXPAND,
    SVG_PIN,
    SVG_SEARCH,
    SVG_SIDEBAR_PANEL,
    SVG_STAR,
    SVG_TREEMAP,
    SVG_WIN_CLOSE,
    SVG_WIN_MAX,
    SVG_WIN_MIN,
    SVG_WIN_RESTORE,
    SVG_ZOOM_RESET,
    _CLR_STAR as _CLR_STAR,
    _PEN_ALERT as _PEN_ALERT,
    _ChevronComboBox,
    _FxStrengthPill,
    _IosToggleSwitch,
    _build_stylesheet,
    _make_caption_icon,
    _make_svg_icon,
    _ui_font_family as _ui_font_family,
    load_app_icon,
)
from scanner.volume_client import StockSessionQuote
from scanner.win_native import (
    HTCAPTION,
    HTCLIENT,
    HTMAXBUTTON,
    NCCALCSIZE_PARAMS,
    WM_ACTIVATE,
    WM_LBUTTONUP,
    WM_MOUSELEAVE,
    WM_MOUSEMOVE,
    WM_NCCALCSIZE,
    WM_NCHITTEST,
    WM_NCLBUTTONDBLCLK,
    WM_NCLBUTTONDOWN,
    WM_NCLBUTTONUP,
    WM_NCMOUSELEAVE,
    WM_NCMOUSEMOVE,
    adjust_maximized_client_rect,
    apply_dwm_to_widget,
    compute_nchittest_edge,
    enable_native_frameless_for_widget,
    get_window_hit_geometry,
    set_windows_app_id,
    track_nonclient_mouse_leave,
    unpack_lparam_xy,
)
from scanner.workers import (
    ExtendedHoursWorker as ExtendedHoursWorker,
    IntlStocksWorker as IntlStocksWorker,
    ScannerWorker as ScannerWorker,
    VolumeWorker as VolumeWorker,
    _remaining_wait as _remaining_wait,
)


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
        "live": "Live feed",
        "stale": "Feed quiet or cooling down",
        "error": "Feed error or rate-limited",
        "off": "Category disabled",
    }
    _GRP_NAME_STYLES = {
        "pinned": "background: transparent; color: #ffffff; font-weight: 500; font-size: 12px;",
        "checked": "background: transparent; color: #d6dbe4; font-weight: 400; font-size: 12px;",
        "unchecked": (
            "background: transparent; color: #5b6270; font-weight: 400; font-size: 12px;"
            " text-decoration: line-through;"
        ),
    }
    _GRP_CNT_STYLES = {
        "pinned": "background: transparent; color: #c0c7d6; font-size: 11px;",
        "checked": "background: transparent; color: #6c7382; font-size: 11px;",
        "unchecked": "background: transparent; color: #4b515e; font-size: 11px;",
    }
    _FILTERED_EVENTS = frozenset((
        QEvent.Type.MouseMove,
        QEvent.Type.MouseButtonPress,
        QEvent.Type.MouseButtonRelease,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.Enter,
        QEvent.Type.Leave,
    ))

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
        self.setWindowTitle("Obscura Market Scanner")
        app_icon = load_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)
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
        self._drag_press_global: QPoint | None = None
        self._drag_from_maximized: bool = False
        self._native_win32_frame: bool = False
        self._nc_max_hover: bool = False
        self._nc_max_pressed: bool = False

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
        self._raw_items: list[AssetItem] = []
        self._ext_quotes: dict[str, StockSessionQuote] = {}
        self._extended_hours_live: bool = False
        self._eu_usd_mode: bool = False
        self._intl_fx_rates: dict[str, float] = {}
        self._dollar_volumes: dict[str, float] = {}
        self._filter_state = FilterState()
        self._mover_tickers: dict[str, list[str]] = {"gain": [], "lose": []}
        self._fx_ranking: list[tuple[str, float]] = []
        self._fx_has_data: bool = False
        self._group_checkboxes: dict[str, QPushButton] = {}
        self._group_name_labels: dict[str, QLabel] = {}
        self._group_count_labels: dict[str, QLabel] = {}
        self._group_pin_buttons: dict[str, QPushButton] = {}
        self._group_style_state: dict[str, tuple[bool, bool]] = {}
        self._group_counts_cache: dict[str, int] = {}
        self._group_pin_active_cache: dict[str, bool] = {}
        self._group_categories_cache: dict[str, set[AssetCategory]] = {}
        self._group_cats_source: tuple[int, int] | None = None
        self._legend_key: tuple | None = None
        self._legend_tooltip_mode: ColorMode | None = None
        self._status_dot_style: str = "color: #f59e0b; font-size: 7px;"
        self._fx_rank_key: tuple | None = None
        self._fx_active_ccy_key: str | None = None
        self._chrome_vis_state: tuple | None = None
        self._movers_btn_state: dict[str, list[tuple[bool, str]]] = {
            "gain": [(False, "—")] * 5,
            "lose": [(False, "—")] * 5,
        }
        self._last_summary_text: str = "Waiting for data..."
        self._last_zoom_text: str = "1.0x"
        self._edge_cursor_shape: Qt.CursorShape | None = None
        self._edge_widgets_set: set[QWidget] = set()
        self._max_icon_is_max: bool | None = None
        self._restoring_state: bool = False
        self._last_update_str = "—"
        self._sidebar_pinned = True
        # Remembered so repeat screenshots open where the last one was saved.
        self._screenshot_dir: str = ""
        self._drawer_open = False
        self._drawer_target_open = False
        self._session_freezer = SessionFreezer(session_clock or DEFAULT_CLOCK)
        self._session_state: SessionState | None = None

        self._worker: ScannerWorker | None = None
        self._vol_worker: VolumeWorker | None = None
        self._ext_worker: ExtendedHoursWorker | None = None
        self._intl_worker: IntlStocksWorker | None = None
        self._category_health: dict[AssetCategory, object] = {}

        self._build_ui(resolved_interval)
        restored_categories = self._restore_ui_state()
        # Restored pins/settings must reach the canvas before the first snapshot,
        # so the very first render already matches the saved view.
        self.canvas._pinned_groups = dict(self._filter_state.pinned_groups)
        self.canvas._watchlist = set(self._filter_state.watchlist)
        self.canvas._alert_threshold = self._filter_state.alert_threshold
        self.canvas._color_mode = self._filter_state.color_mode
        self.canvas._size_mode = self._filter_state.size_mode
        self.canvas._timeframe = self._filter_state.timeframe
        self._refresh_legend_labels(self._filter_state.timeframe)
        self._sync_extended_hours_ui()
        self._sync_eu_usd_ui()
        self._update_responsive_chrome()

        if start_worker:
            self._worker = ScannerWorker(
                obscura_bin=obscura_bin,
                poll_interval=self._current_poll_interval,
                refresh_minutes=refresh_minutes,
                recycle_hours=recycle_hours,
            )
            self._worker.snapshot_ready.connect(self._on_snapshot)
            self._worker.heartbeat_ready.connect(self._on_heartbeat)
            self._worker.status_changed.connect(self._on_status)
            self._worker.category_health_ready.connect(self._on_category_health)
            self._worker.startup_progress.connect(self._on_startup_progress)
            if verbose:
                self._worker.status_changed.connect(self._verbose_status)
                self._worker.snapshot_ready.connect(self._verbose_snapshot)
                self._worker.heartbeat_ready.connect(self._verbose_status)
            if restored_categories is not None:
                self._worker.set_enabled_categories(restored_categories)
            self._worker.start()

            self._vol_worker = VolumeWorker(refresh_seconds=300.0)
            self._vol_worker.volumes_ready.connect(self._on_volumes_ready)
            self._vol_worker.set_active(
                self._filter_state.size_mode == SizeMode.DOLLAR_VOLUME
            )
            self._vol_worker.start()

            self._ext_worker = ExtendedHoursWorker(refresh_seconds=15.0)
            self._ext_worker.quotes_ready.connect(self._on_extended_quotes_ready)
            self._sync_extended_hours_worker()
            self._ext_worker.start()

            self._intl_worker = IntlStocksWorker(
                poll_interval=max(10.0, self._current_poll_interval)
            )
            self._intl_worker.snapshot_ready.connect(self._on_snapshot)
            self._intl_worker.heartbeat_ready.connect(self._on_heartbeat)
            self._intl_worker.category_health_ready.connect(self._on_category_health)
            self._intl_worker.fx_rates_ready.connect(self._on_intl_fx_rates)
            if verbose:
                self._intl_worker.snapshot_ready.connect(self._verbose_snapshot)
                self._intl_worker.heartbeat_ready.connect(self._verbose_status)
            if restored_categories is not None:
                self._intl_worker.set_enabled_categories(restored_categories)
            self._intl_worker.start()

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
            btn = QPushButton(f"  {cat.display_name}")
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
        self.search_input.setToolTip(
            "Search by ticker, name, country, sector, or category (Ctrl+F · Esc to clear)\n"
            "Examples: NVDA, ASML, 7203, nestle, japan autos, france luxury"
        )
        self.search_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.search_input.addAction(
            _make_svg_icon(SVG_SEARCH, color="#7e8594", size=13),
            QLineEdit.ActionPosition.LeadingPosition,
        )
        # Custom high-contrast dark-theme clear button (Qt's built-in Windows
        # clear icon renders faint dark-on-dark inside a #252932 QLineEdit).
        self._search_clear_action = self.search_input.addAction(
            _make_svg_icon(SVG_WIN_CLOSE, color="#9aa1b0", size=11),
            QLineEdit.ActionPosition.TrailingPosition,
        )
        self._search_clear_action.setToolTip("Clear search (Esc)")
        self._search_clear_action.setVisible(False)
        self._search_clear_action.triggered.connect(self._clear_search)
        self.search_input.setMinimumWidth(110)
        self.search_input.setMaximumWidth(270)
        self.search_input.setFixedHeight(26)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self.search_input.clearFocus)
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

        # Inline iOS-style switch next to "US pre-market" / "US after hours" to
        # toggle between frozen previous regular-session close and live extended hours.
        self._ext_hours_wrap = QWidget(topbar)
        self._ext_hours_wrap.setObjectName("extHoursWrap")
        ext_l = QHBoxLayout(self._ext_hours_wrap)
        ext_l.setContentsMargins(4, 0, 0, 0)
        ext_l.setSpacing(5)

        self.ext_hours_switch = _IosToggleSwitch(self._ext_hours_wrap)
        self.ext_hours_switch.setObjectName("extHoursSwitch")
        self.ext_hours_switch.toggled.connect(self._on_extended_hours_toggled)
        ext_l.addWidget(self.ext_hours_switch, 0, Qt.AlignmentFlag.AlignVCenter)

        self._ext_hours_lbl = QPushButton("Prev close", self._ext_hours_wrap)
        self._ext_hours_lbl.setObjectName("extHoursLbl")
        self._ext_hours_lbl.setFlat(True)
        self._ext_hours_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._ext_hours_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ext_hours_lbl.setStyleSheet(
            "QPushButton#extHoursLbl { background: transparent; border: none;"
            " padding: 0px; color: #8c92a0; font-size: 10px; font-weight: 500; }"
            "QPushButton#extHoursLbl:hover { color: #d8dce4; }"
        )
        self._ext_hours_lbl.clicked.connect(self.ext_hours_switch.toggle)
        ext_l.addWidget(self._ext_hours_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self._ext_hours_wrap.setVisible(False)
        tb_layout.addWidget(self._ext_hours_wrap, 0, Qt.AlignmentFlag.AlignVCenter)

        # Inline iOS-style switch to convert EU & Asia stock prices into USD
        self._eu_usd_wrap = QWidget(topbar)
        self._eu_usd_wrap.setObjectName("euUsdWrap")
        eu_l = QHBoxLayout(self._eu_usd_wrap)
        eu_l.setContentsMargins(6, 0, 0, 0)
        eu_l.setSpacing(5)

        self.eu_usd_switch = _IosToggleSwitch(self._eu_usd_wrap)
        self.eu_usd_switch.setObjectName("euUsdSwitch")
        self.eu_usd_switch.toggled.connect(self._on_eu_usd_toggled)
        eu_l.addWidget(self.eu_usd_switch, 0, Qt.AlignmentFlag.AlignVCenter)

        self._eu_usd_lbl = QPushButton("USD", self._eu_usd_wrap)
        self._eu_usd_lbl.setObjectName("euUsdLbl")
        self._eu_usd_lbl.setFlat(True)
        self._eu_usd_lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._eu_usd_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self._eu_usd_lbl.setStyleSheet(
            "QPushButton#euUsdLbl { background: transparent; border: none;"
            " padding: 0px; color: #8c92a0; font-size: 10px; font-weight: 500; }"
            "QPushButton#euUsdLbl:hover { color: #d8dce4; }"
        )
        self._eu_usd_lbl.clicked.connect(self.eu_usd_switch.toggle)
        eu_l.addWidget(self._eu_usd_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        self._eu_usd_wrap.setVisible(False)
        tb_layout.addWidget(self._eu_usd_wrap, 0, Qt.AlignmentFlag.AlignVCenter)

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
        for _, rgb in color_stops():
            chip = QLabel()
            chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chip.setFixedHeight(19)
            chip.setMinimumWidth(34)
            chip.setStyleSheet(
                f"background-color: rgb({rgb[0]}, {rgb[1]}, {rgb[2]});"
                " color: #ffffff; border-radius: 2px;"
                " font-size: 10px; font-weight: 600; padding: 0px 5px;"
            )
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
        self._edge_widgets_set = set(self._edge_widgets)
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
        if not self._restoring_state:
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
    _DRAG_RESTORE_THRESHOLD = 6

    def _clear_window_drag(self) -> None:
        self._drag_offset = None
        self._drag_press_global = None
        self._drag_from_maximized = False

    def _restore_for_drag(self, gp: QPoint) -> None:
        """Un-maximize during a topbar drag and anchor the restored window under gp."""
        press = self._drag_press_global if self._drag_press_global is not None else gp
        old_geo = self.frameGeometry()
        tb_left_before = self._topbar.mapTo(self, QPoint(0, 0)).x()
        tb_w_before = max(1, self._topbar.width())
        tb_ratio = max(
            0.0,
            min(1.0, (press.x() - (old_geo.left() + tb_left_before)) / tb_w_before),
        )
        min_y = self._EDGE_MARGIN + 2
        max_y = max(min_y, self._topbar.height() - 4)
        offset_y = max(min_y, min(max_y, press.y() - old_geo.top()))

        # Read normalGeometry() before showNormal(): on some QPA backends
        # (including offscreen), the restored width briefly lags until resize runs.
        pre_norm = self.normalGeometry()
        norm_w = pre_norm.width() if pre_norm.isValid() and pre_norm.width() > 0 else 0

        self.showNormal()
        self._sync_max_button_icon()
        self._sync_native_window_chrome()

        if norm_w <= 0:
            norm_w = self.width()
        tb_left = (
            self._sidebar_width
            if self._sidebar_pinned
            else (self.collapsed_rail.width() if self.collapsed_rail.isVisible() else 0)
        )
        restored_tb_w = max(1, norm_w - tb_left)
        raw_anchor_x = tb_left + int(round(tb_ratio * restored_tb_w))
        max_anchor_x = max(16, norm_w - 150)
        min_anchor_x = min(tb_left + 16, max_anchor_x)
        anchor_x = max(min_anchor_x, min(max_anchor_x, raw_anchor_x))

        self._drag_offset = QPoint(anchor_x, offset_y)
        self._drag_press_global = None
        self._drag_from_maximized = False
        self._set_edge_cursor_shape(None)
        self.move(gp - self._drag_offset)

    def _sync_native_window_chrome(self) -> None:
        """Apply native Windows 11 Snap/Aero-Snap styles, rounded corners, and shadow."""
        # Gate on _map_fullscreen rather than isFullScreen(): on Windows with a
        # hidden/auto-hide taskbar where rcWork == rcMonitor, Qt also sets
        # WindowFullScreen on a maximized frameless window.
        in_fullscreen = bool(getattr(self, "_map_fullscreen", False))
        if not in_fullscreen:
            self._native_win32_frame = enable_native_frameless_for_widget(self)
        want_rounded = not self.isMaximized() and not in_fullscreen
        dwm_rounded = apply_dwm_to_widget(self, rounded=want_rounded)
        root = self.centralWidget()
        hide_css_border = dwm_rounded or self.isMaximized()
        if root is not None and bool(root.property("dwmRounded")) != hide_css_border:
            root.setProperty("dwmRounded", hide_css_border)
            root.style().unpolish(root)
            root.style().polish(root)

    def _set_max_btn_nc_state(
        self,
        *,
        hover: bool | None = None,
        pressed: bool | None = None,
    ) -> None:
        """Mirror Win32 non-client HTMAXBUTTON hover/pressed visuals onto max_btn."""
        btn = getattr(self, "max_btn", None)
        if btn is None:
            return
        changed = False
        if hover is not None and hover != self._nc_max_hover:
            self._nc_max_hover = hover
            btn.setProperty("ncHover", hover)
            changed = True
        if pressed is not None and pressed != self._nc_max_pressed:
            self._nc_max_pressed = pressed
            btn.setProperty("ncPressed", pressed)
            changed = True
        if changed:
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _hit_test_topbar_local(self, local_pt: QPoint) -> int:
        """Classify a window-local point for Win32 WM_NCHITTEST:
        HTMAXBUTTON over max_btn (Windows 11 Snap Layouts flyout),
        HTCLIENT over interactive topbar widgets, HTCAPTION over draggable titlebar space.
        """
        topbar = getattr(self, "_topbar", None)
        if topbar is None or not topbar.isVisible():
            return HTCLIENT
        tb_pt = topbar.mapFrom(self, local_pt)
        if tb_pt.y() < 0 and local_pt.y() >= 0:
            tb_pt = QPoint(tb_pt.x(), 0)
        if not topbar.rect().contains(tb_pt):
            return HTCLIENT
        max_btn = getattr(self, "max_btn", None)
        if max_btn is not None and max_btn.isVisible():
            mb_pt = max_btn.mapFrom(topbar, tb_pt)
            if max_btn.rect().contains(mb_pt):
                return HTMAXBUTTON
        poll_island = getattr(self, "_poll_island", None)
        ext_wrap = getattr(self, "_ext_hours_wrap", None)
        eu_usd_wrap = getattr(self, "_eu_usd_wrap", None)
        w = topbar.childAt(tb_pt)
        while w is not None and w is not topbar:
            if (
                w is poll_island
                or w is ext_wrap
                or w is eu_usd_wrap
                or isinstance(w, (QAbstractButton, QLineEdit, QComboBox))
            ):
                return HTCLIENT
            w = w.parentWidget()
        return HTCAPTION

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if sys.platform == "win32" and eventType == b"windows_generic_MSG":
            msg = ctypes.wintypes.MSG.from_address(int(message))
            m = msg.message
            if m == WM_NCCALCSIZE:
                if msg.wParam:
                    params = NCCALCSIZE_PARAMS.from_address(msg.lParam)
                    if not getattr(self, "_map_fullscreen", False):
                        adjust_maximized_client_rect(int(msg.hWnd), params.rgrc[0])
                    return True, 0
            elif m == WM_NCHITTEST:
                if getattr(self, "_map_fullscreen", False):
                    return True, HTCLIENT
                geom = get_window_hit_geometry(int(msg.hWnd))
                if geom is not None:
                    (wr_l, wr_t, wr_r, wr_b), (org_x, org_y), dpi, is_zoomed = geom
                    x_phys, y_phys = unpack_lparam_xy(int(msg.lParam))
                    if not is_zoomed:
                        bw = max(5, round(self._EDGE_MARGIN * dpi / 96.0))
                        edge_ht = compute_nchittest_edge(
                            x_phys, y_phys, wr_l, wr_t, wr_r, wr_b, bw
                        )
                        if edge_ht is not None:
                            return True, edge_ht
                    dpr = self.devicePixelRatioF() or (dpi / 96.0) or 1.0
                    local_pt = QPoint(
                        int((x_phys - org_x) / dpr),
                        int((y_phys - org_y) / dpr),
                    )
                    return True, self._hit_test_topbar_local(local_pt)
            elif m == WM_NCMOUSEMOVE:
                if int(msg.wParam) == HTMAXBUTTON:
                    if not self._nc_max_hover:
                        self._set_max_btn_nc_state(hover=True)
                        track_nonclient_mouse_leave(int(msg.hWnd))
                elif self._nc_max_hover:
                    self._set_max_btn_nc_state(hover=False)
                # Let DefWindowProc see hover so Windows 11 opens Snap Layouts flyout.
                return False, 0
            elif m == WM_NCLBUTTONDOWN:
                if int(msg.wParam) == HTMAXBUTTON:
                    self._set_max_btn_nc_state(hover=True, pressed=True)
                    return True, 0
            elif m == WM_NCLBUTTONUP:
                if int(msg.wParam) == HTMAXBUTTON:
                    was_pressed = self._nc_max_pressed
                    self._set_max_btn_nc_state(hover=False, pressed=False)
                    if was_pressed:
                        self._toggle_maximized()
                    return True, 0
                if self._nc_max_pressed:
                    self._set_max_btn_nc_state(pressed=False)
            elif m == WM_NCLBUTTONDBLCLK:
                if int(msg.wParam) == HTMAXBUTTON:
                    return True, 0
            elif m in (WM_NCMOUSELEAVE, WM_MOUSELEAVE, WM_LBUTTONUP):
                if self._nc_max_hover or self._nc_max_pressed:
                    self._set_max_btn_nc_state(hover=False, pressed=False)
            elif m == WM_MOUSEMOVE:
                if self._nc_max_hover:
                    self._set_max_btn_nc_state(hover=False)
            elif m == WM_ACTIVATE:
                if (int(msg.wParam) & 0xFFFF) == 0 and (
                    self._nc_max_hover or self._nc_max_pressed
                ):
                    self._set_max_btn_nc_state(hover=False, pressed=False)
        return super().nativeEvent(eventType, message)

    def _sync_max_button_icon(self) -> None:
        is_max = self.isMaximized()
        if is_max == self._max_icon_is_max:
            return
        self._max_icon_is_max = is_max
        if is_max:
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

    def _set_edge_cursor_shape(self, cursor: Qt.CursorShape | None) -> None:
        if cursor == self._edge_cursor_shape:
            return
        self._edge_cursor_shape = cursor
        if cursor is not None:
            self.setCursor(cursor)
        else:
            self.unsetCursor()

    def _update_edge_cursor(self, pos: QPoint) -> None:
        """Show the resize cursor on the frameless window's sizing border."""
        if self._resize_edge is not None or self.isMaximized():
            return
        edge = self._edge_at(pos)
        cursor = self._edge_cursor(edge) if edge is not None else None
        self._set_edge_cursor_shape(cursor)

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
            self._set_edge_cursor_shape(None)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._resize_edge is None:
            self._set_edge_cursor_shape(None)
        super().leaveEvent(event)

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        et = event.type()
        if et not in self._FILTERED_EVENTS:
            return super().eventFilter(watched, event)

        # Edge-to-edge frameless resize: any edge-touching widget reports
        # pointer activity within _EDGE_MARGIN of the outer window perimeter.
        if (
            not self._native_win32_frame
            and watched in self._edge_widgets_set
            and self._drag_offset is None
            and not self.isMaximized()
            and not self.isFullScreen()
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
                    self._set_edge_cursor_shape(None)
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
                self._set_edge_cursor_shape(None)
                return True

        if watched is getattr(self, "_topbar", None):
            # The topbar is the title bar: drag empty space (including drag-to-restore
            # from maximized), double-click maximizes/restores.
            if et == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.MouseButton.LeftButton:
                    gp = event.globalPosition().toPoint()
                    self._drag_press_global = gp
                    self._drag_from_maximized = self.isMaximized() or self.isFullScreen()
                    self._drag_offset = gp - self.frameGeometry().topLeft()
                    return True
            elif et == QEvent.Type.MouseMove:
                if self._drag_offset is not None:
                    if not (event.buttons() & Qt.MouseButton.LeftButton):
                        self._clear_window_drag()
                        return False
                    gp = event.globalPosition().toPoint()
                    if self._drag_from_maximized:
                        if (
                            self._drag_press_global is not None
                            and (gp - self._drag_press_global).manhattanLength()
                            < self._DRAG_RESTORE_THRESHOLD
                        ):
                            return True
                        self._restore_for_drag(gp)
                    else:
                        self.move(gp - self._drag_offset)
                    return True
            elif et == QEvent.Type.MouseButtonRelease:
                if self._drag_offset is not None or event.button() == Qt.MouseButton.LeftButton:
                    self._clear_window_drag()
                    return True
            elif et == QEvent.Type.MouseButtonDblClick:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._clear_window_drag()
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
        txt = f"{zoom:.1f}x"
        if txt != self._last_zoom_text:
            self._last_zoom_text = txt
            self.zoom_btn.setText(txt)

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

    def _clear_search(self) -> None:
        if self.search_input.text():
            self.search_input.clear()
        self.search_input.clearFocus()

    def _focus_search(self) -> None:
        if self.search_input.isVisible():
            self.search_input.setFocus(Qt.FocusReason.ShortcutFocusReason)
            self.search_input.selectAll()

    def _escape(self) -> None:
        """Esc leaves fullscreen first; otherwise clears FX filter / search and unfocuses search."""
        if getattr(self, "_map_fullscreen", False):
            self._exit_map_fullscreen()
        elif self._filter_state.fx_currency or self.search_input.text():
            self._filter_state.fx_currency = None
            if self.search_input.text():
                self.search_input.clear()
            else:
                self._apply_filters()
            self.search_input.clearFocus()
        elif self.search_input.hasFocus():
            self.search_input.clearFocus()

    def _enter_map_fullscreen(self) -> None:
        if getattr(self, "_map_fullscreen", False):
            return
        # Remember what to restore; geometry is saved so the window comes back
        # exactly as it was rather than snapping to a default size.
        self._pre_fs_geometry = self.geometry()
        self._pre_fs_pinned = self._sidebar_pinned
        self._map_fullscreen = True
        self._chrome_vis_state = None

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
        self._chrome_vis_state = None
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
        if self._vol_worker is not None:
            self._vol_worker.set_active(mode == SizeMode.DOLLAR_VOLUME)
        if not self._restoring_state:
            self._apply_filters()

    def _on_watch_only_toggled(self, checked: bool) -> None:
        self._filter_state.watch_only = checked
        self.watch_only_btn.setIcon(
            _make_svg_icon(SVG_STAR, color="#ffd24a" if checked else "#d0d5df", size=13)
        )
        if not self._restoring_state:
            self._apply_filters()

    def _set_color_mode(self, mode: ColorMode) -> None:
        self._filter_state.color_mode = mode
        self.color_pct_btn.setChecked(mode is ColorMode.PERCENT)
        self.color_sector_btn.setChecked(mode is ColorMode.RELATIVE_SECTOR)
        if self._restoring_state:
            return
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
        if not self._restoring_state:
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
        mode = self.canvas.color_mode
        if mode is ColorMode.RELATIVE_SECTOR:
            window = self.canvas._last_relative_scale or RELATIVE_COLOR_FLOOR
            key: tuple = (mode, window)
        else:
            scale = TIMEFRAME_COLOR_SCALE.get(timeframe, 3.0)
            key = (mode, scale)

        if key == self._legend_key:
            return
        self._legend_key = key

        stops = color_stops()
        n = len(stops)
        if mode is ColorMode.RELATIVE_SECTOR:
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
            if self._legend_tooltip_mode is not mode:
                self._legend_tooltip_mode = mode
                self._legend.setToolTip(
                    "Colour scale — percentage points vs sector average"
                )
        else:
            labels = []
            for val, _ in stops:
                scaled = round((val / 3.0) * scale)
                if scaled == 0:
                    labels.append("0%")
                else:
                    labels.append(f"{scaled:+d}%")
            if self._legend_tooltip_mode is not mode:
                self._legend_tooltip_mode = mode
                self._legend.setToolTip(
                    "Color scale — move percent at the active timeframe"
                )

        for chip, label in zip(self._legend_chips, labels):
            chip.setText(label)

    def _on_timeframe_changed(self) -> None:
        raw = self.tf_combo.currentData()
        if raw is not None:
            self._filter_state.timeframe = Timeframe(raw)
            if not self._restoring_state:
                self._refresh_legend_labels(self._filter_state.timeframe)
                self._apply_filters()

    def _restore_ui_state(self) -> set[AssetCategory]:
        """Apply persisted window/UI state; corrupt values fall back to defaults.

        Category visibility is deliberately NOT restored: every launch starts
        with all asset classes selected so Stocks, Indexes, Cryptos, Bonds,
        Currencies and Commodities all load together on the first poll. A stale saved subset
        would silently keep the worker from ever opening the other tabs.

        Returns the enabled-category set to hand to the worker."""
        self._restoring_state = True
        try:
            return self._restore_ui_state_inner()
        finally:
            self._restoring_state = False

    def _restore_ui_state_inner(self) -> set[AssetCategory]:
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
            self._search_clear_action.setVisible(True)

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

        ext_live = _settings_bool(s.value("v1/extended_hours_live"))
        if ext_live is not None:
            self._extended_hours_live = ext_live
            self.ext_hours_switch.blockSignals(True)
            self.ext_hours_switch.setChecked(ext_live)
            self.ext_hours_switch.blockSignals(False)

        eu_usd = _settings_bool(s.value("v1/eu_stocks_usd"))
        if eu_usd is not None:
            self._eu_usd_mode = eu_usd
            self.eu_usd_switch.blockSignals(True)
            self.eu_usd_switch.setChecked(eu_usd)
            self.eu_usd_switch.blockSignals(False)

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
        s.setValue("v1/extended_hours_live", bool(self._extended_hours_live))
        s.setValue("v1/eu_stocks_usd", bool(self._eu_usd_mode))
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
            if self._intl_worker is not None:
                self._intl_worker.set_poll_interval(max(10.0, actual))
            self.poll_input.setText(f"{int(actual)}" if actual.is_integer() else f"{actual:g}")
            self.poll_input.clearFocus()
            self._poll_island.setStyleSheet("")
        except ValueError:
            self._poll_island.setStyleSheet(
                "QFrame#glassIsland { border: 1px solid rgba(246, 53, 56, 210); background: rgba(246, 53, 56, 28); border-radius: 5px; }"
            )

    def _on_search_changed(self, text: str) -> None:
        self._filter_state.search_query = text
        self._search_clear_action.setVisible(bool(text))
        if self.canvas._zoom > 1.01 or self.canvas._target_zoom > 1.01:
            self.canvas.reset_zoom()
        self._apply_filters()

    def _on_category_toggled(self) -> None:
        enabled = {cat for cat, cb in self.category_checks.items() if cb.isChecked()}
        self._filter_state.enabled_categories = enabled
        if AssetCategory.CURRENCIES not in enabled and self._filter_state.fx_currency:
            self._filter_state.fx_currency = None
        # Drop cached health for newly disabled categories so re-enabling shows
        # stale until the feed reconnects instead of flashing stale green.
        for cat in list(self._category_health):
            if cat not in enabled:
                self._category_health.pop(cat, None)
        if self._worker is not None:
            self._worker.set_enabled_categories(enabled)
        if self._intl_worker is not None:
            self._intl_worker.set_enabled_categories(enabled)
        self._refresh_category_dots()
        self._update_responsive_chrome()
        cur_status = self.status_label.text()
        if cur_status.startswith("LIVE ·"):
            base_status = cur_status.rsplit(" · ", 1)[0]
            self.status_label.setText(
                f"{self._format_live_status(base_status)} · {self._last_update_str}"
            )
        self._rebuild_group_checkboxes()
        # With 31 country groups the list scrolls, and South Korea sat 11 rows
        # below the fold - present but effectively undiscoverable. Scroll the
        # newly enabled category's first group into view so clicking a category
        # actually reveals its countries.
        self._scroll_groups_to_category(enabled)
        self._apply_filters()

    def _scroll_groups_to_category(self, enabled: set[AssetCategory]) -> None:
        """Scroll the MAP FILTER list to the first group of an enabled class."""
        areas = getattr(self, "sb_scroll", None)
        if areas is None or not enabled:
            return
        bar = areas.verticalScrollBar()
        if bar.maximum() <= 0:
            return
        cache = getattr(self, "_group_categories_cache", {})
        inner = areas.widget()
        for group in sorted(cache):
            if not (cache[group] & enabled):
                continue
            btn = self._group_checkboxes.get(group)
            if btn is None or inner is None:
                continue
            # btn.y() is relative to its parent, so map it into the scrolled
            # content before converting to a scroll offset.
            try:
                y_in_content = btn.mapTo(inner, btn.rect().topLeft()).y()
            except Exception:
                return
            target = y_in_content - areas.viewport().height() // 3
            bar.setValue(max(0, min(bar.maximum(), target)))
            return

    def _update_group_row_style(
        self, group: str, checked: bool, *, pinned: bool | None = None
    ) -> None:
        if pinned is None:
            category = self._pin_group_for(group)
            pinned = (
                category is not None
                and self._filter_state.pinned_groups.get(category) == group
            )
        prev = self._group_style_state.get(group)
        new_state = (checked, pinned)
        if prev == new_state:
            return
        prev_pinned = prev[1] if prev is not None else False
        self._group_style_state[group] = new_state

        if pinned != prev_pinned:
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

        style_key = "pinned" if pinned else ("checked" if checked else "unchecked")
        prev_style_key = (
            ("pinned" if prev[1] else ("checked" if prev[0] else "unchecked"))
            if prev is not None
            else None
        )
        if style_key != prev_style_key:
            nl = self._group_name_labels.get(group)
            if nl is not None:
                nl.setStyleSheet(self._GRP_NAME_STYLES[style_key])
            cl = self._group_count_labels.get(group)
            if cl is not None:
                cl.setStyleSheet(self._GRP_CNT_STYLES[style_key])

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
        enabled_cats = self._filter_state.enabled_categories
        pinned_groups = self._filter_state.pinned_groups
        group_counts: dict[str, int] = {}
        group_cats: dict[str, set[AssetCategory]] = {}
        for item in self._all_items:
            g = item.group
            c = item.category
            cats = group_cats.get(g)
            if cats is None:
                group_cats[g] = {c}
            else:
                cats.add(c)
            if c in enabled_cats:
                group_counts[g] = group_counts.get(g, 0) + 1
        self._group_categories_cache = group_cats
        self._group_cats_source = (id(self._all_items), len(self._all_items))
        # Order by asset class first, then alphabetically inside it. Plain
        # alphabetical sorting scattered the 31 country groups across classes,
        # so "South Korea" sat 24th of 31 - present but 440px below the fold and
        # effectively undiscoverable. Grouping by class keeps each tab's
        # countries adjacent, which is what the sidebar is for.
        def _sort_key(name: str) -> tuple[int, str]:
            cats = group_cats.get(name) or set()
            if cats:
                order = sorted(cats, key=lambda c: list(AssetCategory).index(c))
                return (list(AssetCategory).index(order[0]), name.lower())
            return (len(AssetCategory), name.lower())

        available_groups = sorted(group_counts.keys(), key=_sort_key)

        existing = list(self._group_checkboxes.keys())
        if existing == available_groups:
            counts_cache = self._group_counts_cache
            pin_cache = self._group_pin_active_cache
            for grp, count in group_counts.items():
                if counts_cache.get(grp) != count:
                    counts_cache[grp] = count
                    lbl = self._group_count_labels.get(grp)
                    if lbl is not None:
                        lbl.setText(str(count))
                category = self._pin_group_for(grp)
                active = (
                    category is not None
                    and pinned_groups.get(category) == grp
                )
                if pin_cache.get(grp) != active:
                    pin_cache[grp] = active
                    pin_btn = self._group_pin_buttons.get(grp)
                    if pin_btn is not None:
                        pin_btn.setText("⊙" if active else "+")
                        pin_btn.setToolTip(
                            f"Unpin {grp}" if active else f"Show only {grp}"
                        )
                cb = self._group_checkboxes.get(grp)
                if cb is not None:
                    self._update_group_row_style(grp, cb.isChecked(), pinned=active)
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
        self._group_style_state.clear()
        self._group_counts_cache.clear()
        self._group_pin_active_cache.clear()

        # A header whenever the owning asset class changes, so 31 country rows
        # read as "these are the EU countries, these are the Asia ones" instead
        # of one undifferentiated alphabetical wall. This is what makes a late
        # entry like South Korea findable without scrolling blind.
        last_cat: AssetCategory | None = None
        for grp in available_groups:
            owners = group_cats.get(grp) or set()
            cat = (
                sorted(owners, key=lambda c: list(AssetCategory).index(c))[0]
                if owners
                else None
            )
            if cat is not None and cat is not last_cat:
                last_cat = cat
                hdr = QLabel(cat.display_name.upper())
                hdr.setObjectName("mapFilterHdr")
                hdr.setStyleSheet(
                    "color: #7e8594; font-size: 9px; font-weight: 700;"
                    " letter-spacing: 0.8px; padding: 6px 2px 1px 2px;"
                )
                self._groups_layout.insertWidget(
                    self._groups_layout.count() - 1, hdr
                )

            is_checked = grp not in self._filter_state.excluded_groups
            cnt = group_counts[grp]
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
            cnt_lbl = QLabel(str(cnt))
            cnt_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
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
                and pinned_groups.get(pin_group) == grp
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
            self._group_counts_cache[grp] = cnt
            self._group_pin_active_cache[grp] = grouped_pin
            self._update_group_row_style(grp, is_checked, pinned=grouped_pin)
            self._groups_layout.insertWidget(self._groups_layout.count() - 1, btn)

    def _pin_group_for(self, group: str) -> AssetCategory | None:
        """Which asset class a group belongs to (deterministic canonical order)."""
        enabled = self._filter_state.enabled_categories
        pinned = self._filter_state.pinned_groups
        if pinned:
            for cat in AssetCategory:
                if cat in enabled and pinned.get(cat) == group:
                    return cat
        if self._group_cats_source == (id(self._all_items), len(self._all_items)):
            present = self._group_categories_cache.get(group) or set()
        else:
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
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _merge_dollar_volumes(self, items: list[AssetItem]) -> list[AssetItem]:
        vols = self._dollar_volumes
        if not vols:
            return items
        out: list[AssetItem] = []
        changed = False
        for it in items:
            dv = vols.get(it.id)
            if dv is None or dv == it.dollar_volume:
                out.append(it)
            else:
                changed = True
                out.append(
                    AssetItem(
                        id=it.id,
                        ticker=it.ticker,
                        name=it.name,
                        category=it.category,
                        group=it.group,
                        subgroup=it.subgroup,
                        price=it.price,
                        change=it.change,
                        pct_1d=it.pct_1d,
                        pct_1w=it.pct_1w,
                        pct_1m=it.pct_1m,
                        pct_ytd=it.pct_ytd,
                        pct_yoy=it.pct_yoy,
                        market_cap=it.market_cap,
                        dollar_volume=dv,
                        url=it.url,
                        unit=it.unit,
                    )
                )
        return out if changed else items

    def _on_volumes_ready(self, vols: dict[str, float]) -> None:
        self._dollar_volumes.update(vols)
        self._raw_items = self._merge_dollar_volumes(self._raw_items)
        self._all_items = self._merge_dollar_volumes(self._all_items)
        if self._filter_state.size_mode == SizeMode.DOLLAR_VOLUME:
            self._apply_filters()

    def _resolve_session_items(
        self, raw_items: list[AssetItem], now: datetime
    ) -> list[AssetItem]:
        """Resolve off-hours US stocks (live vs regular close) and optional EU USD prices."""
        state = self._session_freezer.clock.state_at(now)
        if state is SessionState.OPEN:
            resolved = self._session_freezer.apply(raw_items, now)
        else:
            live_ext = self._extended_hours_live and state in (
                SessionState.PRE,
                SessionState.POST,
            )
            if live_ext:
                resolved = (
                    apply_stock_session_quotes(
                        raw_items, self._ext_quotes, state, live_extended=True
                    )
                    if self._ext_quotes
                    else raw_items
                )
            elif self._session_freezer.has_frozen:
                resolved = self._session_freezer.apply(raw_items, now)
            elif self._ext_quotes:
                resolved = apply_stock_session_quotes(
                    raw_items, self._ext_quotes, state, live_extended=False
                )
            else:
                resolved = raw_items

        if self._eu_usd_mode:
            resolved = convert_intl_stocks_to_usd(resolved, self._intl_fx_rates)
        return resolved

    def _reapply_session_items(self) -> None:
        if not self._raw_items:
            return
        self._all_items = self._resolve_session_items(
            self._raw_items, datetime.now(timezone.utc)
        )
        self._apply_filters()

    def _on_intl_fx_rates(self, rates: dict[str, float]) -> None:
        if not rates:
            return
        self._intl_fx_rates.update(rates)
        if self._eu_usd_mode and self._raw_items:
            self._reapply_session_items()

    def _sync_eu_usd_ui(self) -> None:
        usd = bool(self._eu_usd_mode)
        if usd:
            self._eu_usd_lbl.setStyleSheet(
                "QPushButton#euUsdLbl { background: transparent; border: none;"
                " padding: 0px; color: #34c759; font-size: 10px; font-weight: 600; }"
                "QPushButton#euUsdLbl:hover { color: #52dc75; }"
            )
            tip = (
                "EU & Asia Stocks prices are converted to USD using live FX rates.\n"
                "Switch OFF to show native local currencies (EUR, GBP, CHF, JPY, HKD, TWD, KRW, etc.)."
            )
        else:
            self._eu_usd_lbl.setStyleSheet(
                "QPushButton#euUsdLbl { background: transparent; border: none;"
                " padding: 0px; color: #8c92a0; font-size: 10px; font-weight: 500; }"
                "QPushButton#euUsdLbl:hover { color: #d8dce4; }"
            )
            tip = (
                "EU & Asia Stocks prices are shown in native local currencies (EUR, GBP, CHF, JPY, HKD, TWD, KRW, etc.).\n"
                "Switch ON to convert all EU & Asia Stocks prices to USD using live FX rates."
            )
        self.eu_usd_switch.setToolTip(tip)
        self._eu_usd_lbl.setToolTip(tip)

    def _on_eu_usd_toggled(self, checked: bool) -> None:
        self._eu_usd_mode = bool(checked)
        self._sync_eu_usd_ui()
        if not self._restoring_state:
            self._reapply_session_items()

    def _on_extended_quotes_ready(self, quotes: dict[str, StockSessionQuote]) -> None:
        if not quotes:
            return
        self._ext_quotes.update(quotes)
        if self._session_state is not SessionState.OPEN and self._raw_items:
            self._reapply_session_items()

    def _sync_extended_hours_worker(self) -> None:
        if self._ext_worker is None:
            return
        state = self._session_state
        if state is None:
            state = self._session_freezer.clock.state_at(datetime.now(timezone.utc))
        active = state is not SessionState.OPEN
        live_poll = bool(
            self._extended_hours_live and state in (SessionState.PRE, SessionState.POST)
        )
        self._ext_worker.set_mode(active=active, live_poll=live_poll)

    def _sync_extended_hours_ui(self) -> None:
        state = self._session_state
        if state is None:
            state = self._session_freezer.clock.state_at(datetime.now(timezone.utc))
        live = bool(self._extended_hours_live)
        in_ext = state in (SessionState.PRE, SessionState.POST)
        session_name = "pre-market" if state is SessionState.PRE else "after-hours"

        if live:
            self._ext_hours_lbl.setText("Live")
            self._ext_hours_lbl.setStyleSheet(
                "QPushButton#extHoursLbl { background: transparent; border: none;"
                " padding: 0px; color: #34c759; font-size: 10px; font-weight: 600; }"
                "QPushButton#extHoursLbl:hover { color: #52dc75; }"
            )
            tip = (
                f"Showing live US {session_name} prices & % changes vs. previous close.\n"
                "Switch OFF to freeze all US stocks on the previous regular session close."
            )
        else:
            self._ext_hours_lbl.setText("Prev close")
            self._ext_hours_lbl.setStyleSheet(
                "QPushButton#extHoursLbl { background: transparent; border: none;"
                " padding: 0px; color: #8c92a0; font-size: 10px; font-weight: 500; }"
                "QPushButton#extHoursLbl:hover { color: #d8dce4; }"
            )
            tip = (
                "Showing frozen previous regular session close for all US stocks.\n"
                f"Switch ON for live US {session_name} prices & % changes."
            )
        self.ext_hours_switch.setToolTip(tip)
        self._ext_hours_lbl.setToolTip(tip)

        if state is SessionState.OPEN:
            self.canvas.set_session_note("")
            self.session_label.setToolTip(
                "US regular session is open — US Stocks update live. "
                "EU Stocks, Asia Stocks, Indexes, Cryptos, Bonds, Currencies and Commodities are unaffected."
            )
        elif in_ext and live:
            self.canvas.set_session_note(
                f"US {session_name} (live extended hours)"
            )
            self.session_label.setToolTip(
                f"{state.value} — showing live US {session_name} quotes for US Stocks. "
                "Switch OFF to freeze on the last completed regular session. "
                "EU Stocks, Asia Stocks, Indexes, Cryptos, Bonds, Currencies and Commodities are unaffected."
            )
        else:
            self.canvas.set_session_note("Last completed US session — not live")
            self.session_label.setToolTip(
                f"{state.value} — US Stocks show the last completed US session while closed. "
                "EU Stocks, Asia Stocks, Indexes, Cryptos, Bonds, Currencies and Commodities are unaffected."
            )
        self._sync_extended_hours_worker()
        self._update_responsive_chrome()

    def _on_extended_hours_toggled(self, checked: bool) -> None:
        self._extended_hours_live = bool(checked)
        self._sync_extended_hours_ui()
        if not self._restoring_state:
            self._reapply_session_items()

    def _enabled_item_count(self) -> int:
        enabled = self._filter_state.enabled_categories
        if not enabled or not self._all_items:
            return 0
        return sum(1 for it in self._all_items if it.category in enabled)

    def _format_live_status(self, status: str) -> str:
        if status.startswith("LIVE ·"):
            enabled_count = self._enabled_item_count()
            if enabled_count > 0:
                suffix = ""
                paren = status.find(" (")
                if paren >= 0:
                    suffix = status[paren:]
                return f"LIVE · {enabled_count} assets{suffix}"
        return status

    def _on_heartbeat(self, status: str) -> None:
        """Fast path when a poll tick confirmed zero price/pct changes across all feeds."""
        self._last_update_str = time.strftime("%H:%M:%S")
        if self._enabled_item_count() > 0:
            self._set_status_dot_style("color: #30cc5a; font-size: 9px;")
        self.status_label.setText(f"{self._format_live_status(status)} · {self._last_update_str}")
        self._refresh_session_state()

    def _set_status_dot_style(self, style: str) -> None:
        if style != self._status_dot_style:
            self._status_dot_style = style
            self._status_dot.setStyleSheet(style)

    def _on_snapshot(self, items: list[AssetItem], status: str) -> None:
        # Merge incoming items for enabled categories so hiding a category temporarily
        # preserves the others cleanly while keeping fresh updates.
        now = datetime.now(timezone.utc)
        if items:
            if self._raw_items:
                incoming_cats = {it.category for it in items}
                kept = [it for it in self._raw_items if it.category not in incoming_cats]
                merged_raw = (kept + items) if kept else list(items)
            else:
                merged_raw = list(items)
            self._raw_items = self._merge_dollar_volumes(merged_raw)
            self._all_items = self._resolve_session_items(self._raw_items, now)
            if self._vol_worker is not None:
                self._vol_worker.submit_items(self._raw_items)
            if self._ext_worker is not None:
                self._ext_worker.submit_items(self._raw_items)
        self._last_update_str = time.strftime("%H:%M:%S")
        if items or self._enabled_item_count() > 0:
            self._set_status_dot_style("color: #30cc5a; font-size: 9px;")
        else:
            self._set_status_dot_style("color: #6b7280; font-size: 9px;")
        self.status_label.setText(f"{self._format_live_status(status)} · {self._last_update_str}")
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
        prev_state = self._session_state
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
        self._sync_extended_hours_ui()
        if prev_state is not None and self._raw_items:
            self._all_items = self._resolve_session_items(self._raw_items, now)
            self._apply_filters()

    def _on_status(self, status: str) -> None:
        is_warn = any(k in status.lower() for k in ("error", "rate", "cool", "warn"))
        has_live = self._enabled_item_count() > 0
        if has_live and not is_warn:
            # Don't let a slower worker's startup banner ("Connecting...") overwrite
            # an already-live heatmap (e.g. EU/Asia loaded in 0.4s before TE finishes).
            return
        if is_warn:
            self.canvas.set_loading(False)
        self._set_status_dot_style(
            "color: #f63538; font-size: 9px;"
            if is_warn
            else "color: #f59e0b; font-size: 9px;"
        )
        self.status_label.setText(status)
        if not has_live:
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
        active_ccy = (self._filter_state.fx_currency or "").strip().upper()
        active_fx = self._has_active_fx_universe()
        if active_fx:
            fx_sig = tuple(
                (it.ticker, it.pct_for(tf))
                for it in self._all_items
                if it.category is AssetCategory.CURRENCIES
            )
            rank_key: tuple = (True, tf, fx_sig)
        else:
            rank_key = (False, tf)

        if rank_key == self._fx_rank_key:
            if active_ccy != self._fx_active_ccy_key:
                self._fx_active_ccy_key = active_ccy
                n_live = len(self._fx_ranking)
                for idx in range(n_live):
                    pill = self._fx_pills[idx]
                    want_chk = active_ccy == pill.currency
                    if pill.isChecked() != want_chk:
                        pill.blockSignals(True)
                        pill.setChecked(want_chk)
                        pill.blockSignals(False)
            return

        self._fx_rank_key = rank_key
        self._fx_active_ccy_key = active_ccy
        if active_fx:
            ranking = compute_fx_strength(self._all_items, tf)
        else:
            ranking = []
        self._fx_ranking = ranking
        self._fx_has_data = bool(ranking)
        title_txt = f"FX · {tf.value}"
        if self._fx_title_lbl.text() != title_txt:
            self._fx_title_lbl.setText(title_txt)

        max_abs = max((abs(score) for _, score in ranking), default=0.0)
        is_flat = max_abs <= 1e-6
        n = len(ranking)

        for idx, pill in enumerate(self._fx_pills):
            if idx < n:
                ccy, score = ranking[idx]
                ratio = (abs(score) / max_abs) if not is_flat else 0.0
                r, g, b = change_to_rgb(score, AssetCategory.CURRENCIES, tf)
                pill.set_strength(ccy, score, ratio, QColor(r, g, b))
                want_chk = active_ccy == ccy
                if pill.isChecked() != want_chk:
                    pill.blockSignals(True)
                    pill.setChecked(want_chk)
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
                if not pill.isVisible():
                    pill.setVisible(True)
            else:
                if pill.currency:
                    pill.currency = ""
                if pill.isChecked():
                    pill.blockSignals(True)
                    pill.setChecked(False)
                    pill.blockSignals(False)
                if pill.isVisible():
                    pill.setVisible(False)

        self._update_responsive_chrome()

    def _update_movers(self, visible: list[AssetItem]) -> None:
        tf = self._filter_state.timeframe
        gainers, losers = compute_top_movers(visible, tf, n=5)
        for kind, movers in (("gain", gainers), ("lose", losers)):
            btns = self._movers_rows[kind]
            state = self._movers_btn_state[kind]
            tickers: list[str] = []
            n_movers = len(movers)
            for idx, btn in enumerate(btns):
                if idx < n_movers:
                    item = movers[idx]
                    pct = item.pct_for(tf)
                    txt = f"{item.ticker}  {format_pct(pct)}"
                    prev_vis, prev_txt = state[idx]
                    if prev_txt != txt:
                        btn.setText(txt)
                    if not prev_vis:
                        btn.setVisible(True)
                    state[idx] = (True, txt)
                    tickers.append(item.ticker)
                else:
                    prev_vis, prev_txt = state[idx]
                    if prev_vis:
                        btn.setVisible(False)
                        state[idx] = (False, prev_txt)
            self._mover_tickers[kind] = tickers

    def _refresh_category_dots(self) -> None:
        for cat, dot in self._category_dots.items():
            if cat not in self._filter_state.enabled_categories:
                state = "off"
            else:
                h = self._category_health.get(cat)
                if h is None:
                    state = "stale"  # no report yet (startup or cooldown)
                elif getattr(h, "rate_limited_status", None) is not None or not getattr(h, "ok", False):
                    state = "error"
                elif getattr(h, "stale", False):
                    state = "stale"
                else:
                    state = "live"
            if self._category_dot_state.get(cat) != state:
                self._category_dot_state[cat] = state
                dot.setStyleSheet(self._DOT_STYLES[state])
                dot.setToolTip(self._DOT_TOOLTIPS[state])

    def _on_category_health(self, health: dict) -> None:
        # Merge per-worker health reports so TE feeds and EU/Asia feeds never
        # clobber each other's status dots; an empty dict resets all cached health.
        if not health:
            self._category_health.clear()
        else:
            self._category_health.update(health)
        self._refresh_category_dots()

    def _on_startup_progress(self, opened: int, total: int) -> None:
        self.canvas.set_loading_progress(opened, total)

    def _on_pin_toggled(self, category: AssetCategory, group: str) -> None:
        toggle_pinned_group(self._filter_state, category, group)
        self._rebuild_group_checkboxes()
        self._apply_filters()

    def _on_asset_activated(self, item: AssetItem) -> None:
        """Open the asset's quote page (Trading Economics or Yahoo Finance) in the browser."""
        url = asset_page_url(item)
        if not url:
            # The source page exposed no link for this asset; nothing to open.
            self.status_label.setText(f"No page available for {item.ticker}")
            return
        QDesktopServices.openUrl(QUrl(url))
        self.status_label.setText(f"Opened {item.ticker} on {asset_source_name(item)}")

    def _toggle_watch(self, item: AssetItem) -> None:
        """Star or unstar an asset (Ctrl+click on its tile)."""
        if item.id in self._filter_state.watchlist:
            self._filter_state.watchlist.discard(item.id)
            self.status_label.setText(f"Unstarred {item.ticker}")
        else:
            self._filter_state.watchlist.add(item.id)
            self.status_label.setText(f"Starred {item.ticker}")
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
            self._rebuild_group_checkboxes()
        # Clear an active FX pill filter if Currencies is now hidden by MAP FILTER
        # or Watchlist only, so non-FX tiles aren't left unexpectedly blank.
        if self._filter_state.fx_currency and not self._has_active_fx_universe():
            self._filter_state.fx_currency = None
        visible = filter_assets(self._all_items, self._filter_state)
        empty_msg = None
        if not self._filter_state.enabled_categories:
            empty_msg = "All categories hidden — enable US Stocks, EU Stocks, Asia Stocks, Indexes, Cryptos, Bonds, Currencies, or Commodities in the sidebar."
        elif not visible and self._filter_state.watch_only:
            empty_msg = (
                "Watchlist is empty — Ctrl+click a tile to star it, "
                "or turn off Watchlist only."
            )
        elif self._all_items and not visible:
            q_txt = self._filter_state.search_query.strip()
            if q_txt:
                unfiltered_hits = filter_assets(
                    self._all_items, FilterState(search_query=q_txt)
                )
                if unfiltered_hits:
                    empty_msg = (
                        f'No visible matches for "{q_txt}" — matches exist in hidden '
                        "categories or filters (press Esc to clear)."
                    )
                else:
                    empty_msg = f'No assets match "{q_txt}" — press Esc to clear search.'
            else:
                empty_msg = "No matching assets for the current filter."

        # Single batched canvas update: universe, pins, watchlist, color mode,
        # and visible items are handed over together so _recompute() runs once.
        tf = self._filter_state.timeframe
        self.canvas.set_data(
            visible,
            self._filter_state.size_mode,
            tf,
            empty_message=empty_msg,
            has_source_data=bool(self._all_items),
            universe=self._all_items,
            pinned_groups=self._filter_state.pinned_groups,
            watchlist=self._filter_state.watchlist,
            color_mode=self._filter_state.color_mode,
        )
        # After set_data, because the derived relative window is only known once
        # the canvas has recomputed. Labelling before this made the legend always
        # describe the previous render.
        self._refresh_legend_labels(tf)

        gainers = 0
        losers = 0
        for item in visible:
            pct = item.pct_for(tf)
            if pct:
                if pct > 0.0:
                    gainers += 1
                elif pct < 0.0:
                    losers += 1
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
            cat_order = {c: idx for idx, c in enumerate(AssetCategory)}
            names = ", ".join(
                f"{g} ({c.display_name})"
                for c, g in sorted(
                    self._filter_state.pinned_groups.items(),
                    key=lambda kv: cat_order.get(kv[0], 99),
                )
            )
            pin_note = f"  |  Pinned: {names}"
        fx_note = (
            f"  |  FX: {self._filter_state.fx_currency}"
            if self._filter_state.fx_currency
            else ""
        )
        summary_txt = (
            f"Showing {len(visible)} / {len(self._all_items)}   ▲ {gainers}   ▼ {losers}   ● {flat}"
            f"{scale_note}{pin_note}{fx_note}"
        )
        if summary_txt != self._last_summary_text:
            self._last_summary_text = summary_txt
            self.summary_label.setText(summary_txt)
        self._update_movers(visible)
        self._update_fx_strength()

    def load_snapshot_for_test(self, items: list[AssetItem], status: str = "SNAPSHOT") -> None:
        self._on_snapshot(items, status)

    def _update_responsive_chrome(self) -> None:
        """Show/hide secondary topbar & bottombar elements based on map-column width."""
        map_fs = bool(getattr(self, "_map_fullscreen", False))
        left_w = (
            self._sidebar_width
            if self._sidebar_pinned
            else (0 if map_fs else self.collapsed_rail.width())
        )
        bar_w = max(0, self.width() - left_w)

        show_badge = (
            self._filter_state.color_mode is ColorMode.RELATIVE_SECTOR
            and bar_w >= 330
        )
        # Account for the VS SECTOR pill (~84px with spacing) so left-side
        # controls shed earlier instead of overlapping at narrow widths.
        eff_w = bar_w - (88 if show_badge else 0)

        show_ext_toggle = (
            self._session_state in (SessionState.PRE, SessionState.POST)
            and eff_w >= 930
        )
        show_eu_usd = (
            bool(self._filter_state.enabled_categories & INTL_STOCK_CATEGORIES)
            and eff_w >= (995 if show_ext_toggle else 910)
        )

        vis = (
            show_badge,
            bar_w >= 230,
            eff_w >= 375,
            eff_w >= 455,
            eff_w >= 535,
            eff_w >= 575,
            eff_w >= 645,
            eff_w >= 775,
            eff_w >= 835,
            show_ext_toggle,
            show_eu_usd,
            bar_w >= 295,
            bar_w >= 430,
            self._fx_has_data and not map_fs and bar_w >= 680,
        )
        prev = self._chrome_vis_state
        if vis == prev:
            return
        self._chrome_vis_state = vis

        if prev is None or vis[0] != prev[0]:
            self.color_mode_badge.setVisible(vis[0])
        if prev is None or vis[1] != prev[1]:
            self.pin_btn.setVisible(vis[1])
            self._tb_sep_right.setVisible(vis[1])
        if prev is None or vis[2] != prev[2]:
            self.search_input.setVisible(vis[2])
        if prev is None or vis[3] != prev[3]:
            self._poll_island.setVisible(vis[3])
        if prev is None or vis[4] != prev[4]:
            self.zoom_btn.setVisible(vis[4])
            self._tb_sep_left.setVisible(vis[4])
        if prev is None or vis[5] != prev[5]:
            self._status_dot.setVisible(vis[5])
        if prev is None or vis[6] != prev[6]:
            self.status_label.setVisible(vis[6])
        if prev is None or vis[7] != prev[7]:
            self._session_dot.setVisible(vis[7])
        if prev is None or vis[8] != prev[8]:
            self.session_label.setVisible(vis[8])
        if prev is None or vis[9] != prev[9]:
            self._ext_hours_wrap.setVisible(vis[9])
        if prev is None or vis[10] != prev[10]:
            self._eu_usd_wrap.setVisible(vis[10])
        if prev is None or vis[11] != prev[11]:
            self._legend.setVisible(vis[11])
        if prev is None or vis[12] != prev[12]:
            self.summary_label.setVisible(vis[12])
        if prev is None or vis[13] != prev[13]:
            self._fx_strip.setVisible(vis[13])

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
        if self._ext_worker is not None:
            self._ext_worker.stop()
            if not self._ext_worker.wait(2000):
                self._ext_worker.terminate()
                self._ext_worker.wait(500)
        if self._intl_worker is not None:
            self._intl_worker.stop()
            if not self._intl_worker.wait(2000):
                self._intl_worker.terminate()
                self._intl_worker.wait(500)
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
    # Must run before QApplication so Windows pins our logo to the taskbar
    # instead of inheriting python.exe's default icon.
    set_windows_app_id()
    app = QApplication.instance() or QApplication([])
    app.setFont(QFont(_ui_font_family(), 9))
    app_icon = load_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)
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
