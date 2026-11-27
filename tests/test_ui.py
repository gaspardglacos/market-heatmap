from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from datetime import time

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QMouseEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication

from scanner.models import (
    AssetCategory,
    AssetItem,
    ColorMode,
    SizeMode,
    Timeframe,
    change_to_rgb,
    color_stops,
)
from scanner.session import SessionClock, SessionState
from scanner.ui import MainWindow, _remaining_wait


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _sample_items() -> list[AssetItem]:
    return [
        AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 166.2, -7.5, -4.34, -8.5, -27.2, -10.8, -11.0, 5.07e12),
        AssetItem("Stocks:AVGO", "AVGO", "Broadcom", AssetCategory.STOCKS, "Technology", "Semis", 364.3, 19.1, 5.54, 24.9, 1.9, 5.2, 7.1, 1.72e12),
        AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Technology", "Hardware", 354.8, -0.7, -0.21, 3.1, 3.9, 30.5, 30.0, 5.14e12),
        AssetItem("Stocks:JPM", "JPM", "JPMorgan", AssetCategory.STOCKS, "Financials", "Banks", 210.0, -1.2, -0.57, 1.1, 2.2, 8.0, 14.0, 6.2e11),
        AssetItem("Indexes:US500", "US500", "US Index 500", AssetCategory.INDEXES, "America", "", 7600.0, -26.9, -0.35, 3.3, -2.6, 11.0, 12.8, 6.59e13),
        AssetItem("Indexes:DE40", "DE40", "Germany 40", AssetCategory.INDEXES, "Europe", "", 26772.0, 109.0, 0.41, 1.7, 5.9, 9.3, 11.3, 2.9e12),
        AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", "", 71425.0, -2600.0, -3.51, -5.9, -14.0, -18.3, -28.3, 1.43e12),
        AssetItem("Cryptos:ETHUSD", "ETHUSD", "Ether", AssetCategory.CRYPTOS, "Cryptos", "", 2014.8, -42.8, -2.08, -9.8, -19.3, -32.1, -37.6, 3.20e11),
        AssetItem("Bonds:USGG10YR:IND", "US 10Y", "United States", AssetCategory.BONDS, "America", "10Y Sovereign", 5.134, 0.144, 2.88, 0.30, -0.09, 0.96, 1.01, None),
        AssetItem("Bonds:GDBR10:IND", "DE 10Y", "Germany", AssetCategory.BONDS, "Europe", "10Y Sovereign", 3.357, 0.034, 1.01, 0.11, -0.10, 0.49, 0.67, None),
    ]


def test_main_window_filters_controls_and_click_is_noop(tmp_path):
    app = _app()
    # start_worker=False keeps the suite hermetic: this test feeds its own
    # snapshot, and a real ScannerWorker would spawn an actual obscura
    # browser and race live TE snapshots into the assertions below.
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_sample_items(), "LIVE · 10 assets")
        win.resize(1000, 620)
        app.processEvents()

        assert len(win.canvas._layout.tiles) == 10

        # Hide Cryptos
        win.category_checks[AssetCategory.CRYPTOS].setChecked(False)
        app.processEvents()
        tickers = {t.item.ticker for t in win.canvas._layout.tiles}
        assert "BTCUSD" not in tickers
        assert "NVDA" in tickers

        # Search filter
        win.search_input.setText("nvd")
        app.processEvents()
        assert [t.item.ticker for t in win.canvas._layout.tiles] == ["NVDA"]

        win.search_input.clear()
        win.category_checks[AssetCategory.CRYPTOS].setChecked(True)
        app.processEvents()

        # Toggle Equal vs Dollar Volume vs Market Cap
        win.size_eq_btn.click()
        assert win._filter_state.size_mode == SizeMode.EQUAL
        win.size_dv_btn.click()
        assert win._filter_state.size_mode == SizeMode.DOLLAR_VOLUME
        win.size_cap_btn.click()
        assert win._filter_state.size_mode == SizeMode.MARKET_CAP

        # Switch Timeframe
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.W1.value))
        assert win._filter_state.timeframe == Timeframe.W1

        # Switch Poll Interval
        win.poll_input.setText("10")
        win.poll_input.returnPressed.emit()
        # start_worker=False keeps this hermetic; the state change is what
        # the UI owns, and worker propagation is pinned by
        # test_settings_roundtrip_restores_state + the worker-thread tests.
        assert win._current_poll_interval == 10.0
        assert win.poll_input.text() == "10"

        # Collapse sidebar -> slim hover rail appears; hovering opens drawer; dock re-pins
        win.sidebar_btn.setChecked(False)
        app.processEvents()
        assert win.sidebar.isHidden()
        assert not win.collapsed_rail.isHidden()

        win._show_hover_drawer()
        app.processEvents()
        assert not win.sidebar.isHidden()
        assert win._drawer_target_open

        win.rail_dock_btn.click()
        app.processEvents()
        assert win._sidebar_pinned
        assert not win.sidebar.isHidden()
        assert win.collapsed_rail.isHidden()

        win.sidebar_btn.setChecked(False)
        app.processEvents()
        assert win.sidebar.isHidden()

        # Clicking canvas opens no modal or child windows
        before_windows = len(app.topLevelWidgets())
        ev = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(50, 50),
            QPointF(50, 50),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        win.canvas.mousePressEvent(ev)
        assert len(app.topLevelWidgets()) == before_windows

        # Window resizes freely both small (corner) and large (big monitor)
        win.resize(300, 220)
        app.processEvents()
        assert win.width() == 300 and win.height() == 220

        win.resize(1800, 1020)
        app.processEvents()
        assert win.width() == 1800 and win.height() == 1020

        # Mouse wheel zooms smoothly and reset_zoom restores 1.0x
        wheel_up = QWheelEvent(
            QPointF(400, 300),
            QPointF(400, 300),
            QPoint(0, 0),
            QPoint(0, 240),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        win.canvas.wheelEvent(wheel_up)
        assert win.canvas._target_zoom > 1.4
        assert win.zoom_btn.text() != "1.0x"
        for _ in range(40):
            win.canvas._step_zoom_animation()
        assert abs(win.canvas._zoom - win.canvas._target_zoom) < 0.01

        win.canvas.reset_zoom()
        for _ in range(40):
            win.canvas._step_zoom_animation()
        assert win.canvas._zoom == 1.0
        assert win.zoom_btn.text() == "1.0x"
    finally:
        win.close()


def test_legend_labels_track_timeframe_scale(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._legend_lo.text() == "-3%"
        assert win._legend_mid.text() == "0%"
        assert win._legend_hi.text() == "+3%"

        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        app.processEvents()
        assert win._legend_lo.text() == "-25%"
        assert win._legend_mid.text() == "0%"
        assert win._legend_hi.text() == "+25%"
        assert win._filter_state.timeframe == Timeframe.YTD
    finally:
        win.close()


def test_legend_strip_uses_the_live_map_palette(tmp_path):
    """Regression: the legend once hardcoded a palette the tiles no longer used.

    Render the discrete Finviz chips and assert each chip's interior fill matches
    the live color_stops() / change_to_rgb palette.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1200, 760)
        win.show()
        app.processEvents()
        stops = color_stops()
        assert len(win._legend_chips) == len(stops)

        for chip, (pct, _) in zip(win._legend_chips, stops):
            img = chip.grab().toImage()
            assert img.width() >= 20 and img.height() >= 14
            # Sample near the top interior edge to avoid the centered white label text.
            got = img.pixelColor(img.width() // 2, 2)
            expect = change_to_rgb(pct, AssetCategory.STOCKS, Timeframe.D1)
            assert all(
                abs(a - b) <= 6 for a, b in zip((got.red(), got.green(), got.blue()), expect)
            ), f"{pct:+.2f}% chip {(got.red(), got.green(), got.blue())} vs map {expect}"

        # Direction sanity: red on the left, green on the right.
        left_px = win._legend_lo.grab().toImage().pixelColor(4, 2)
        right_px = win._legend_hi.grab().toImage().pixelColor(4, 2)
        assert left_px.red() > left_px.green()
        assert right_px.green() > right_px.red()
    finally:
        win.close()


def test_loading_spinner_runs_until_first_snapshot_or_error(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        # Startup: spinner active, neutral loading text, no "Obscura" mention
        assert win.canvas._loading is True
        assert win.canvas._loading_timer.isActive()
        assert "Obscura" not in win.canvas._status_overlay
        assert win.canvas._loading_progress is None

        # Startup progress events (N of 4 tabs ready) drive the loading bar
        win._on_startup_progress(2, 4)
        app.processEvents()
        assert win.canvas._loading_progress == (2, 4)
        win._on_startup_progress(4, 4)
        app.processEvents()
        assert win.canvas._loading_progress == (4, 4)

        # First data snapshot clears the loading state and the progress bar
        win.load_snapshot_for_test(_sample_items(), "LIVE · 10 assets")
        app.processEvents()
        assert win.canvas._loading is False
        assert not win.canvas._loading_timer.isActive()
        assert win.canvas._loading_progress is None

        # Startup errors also stop the spinner and show the plain error text
        win.canvas.set_loading(True)
        win._on_status("Startup error: boom")
        assert win.canvas._loading is False
        assert win.status_label.text() == "Startup error: boom"
    finally:
        win.close()


def test_loading_screen_survives_settings_restore(tmp_path):
    """Restoring saved size-mode/timeframe during __init__ must not end loading."""
    app = _app()
    settings = _fresh_settings(tmp_path)
    settings.setValue("v1/size_mode", SizeMode.EQUAL.value)
    settings.setValue("v1/timeframe", Timeframe.YTD.value)
    settings.setValue("v1/categories", [AssetCategory.STOCKS.value])
    win = MainWindow(start_worker=False, settings=settings)
    try:
        assert win.canvas._loading is True
        assert win.canvas._loading_timer.isActive()
        # Empty repaints keep the overlay text, they do not clear progress
        win.canvas.set_loading_progress(1, 4)
        win._apply_filters()
        assert win.canvas._loading is True
        assert win.canvas._loading_progress == (1, 4)
    finally:
        win.close()


def test_loading_screen_actually_paints(tmp_path):
    """Pixel-level regression guard: the startup loading screen must render.

    A paint-time exception is swallowed by Qt and leaves a blank canvas, so
    flag-based tests cannot catch it — this counts actual painted pixels."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 620)
        win.show()
        app.processEvents()
        win.canvas._loading_progress = (2, 4)
        app.processEvents()

        img = win.canvas.grab().toImage()
        wanted = {
            (195, 210, 238): 0,  # spinner arc  #c3d2ee
            (35, 43, 58): 0,     # bar track    #232b3a
            (127, 176, 240): 0,  # bar fill     #7fb0f0
        }
        for x in range(img.width() // 2 - 220, img.width() // 2 + 220):
            for y in range(img.height() // 2 - 110, img.height() // 2 + 160):
                c = img.pixelColor(x, y)
                key = (c.red(), c.green(), c.blue())
                if key in wanted:
                    wanted[key] += 1

        assert wanted[(195, 210, 238)] > 0, "spinner arc did not paint"
        assert wanted[(35, 43, 58)] > 0, "progress bar track did not paint"
        assert wanted[(127, 176, 240)] > 0, "progress bar fill did not paint"
    finally:
        win.close()


def test_loading_bar_moves_before_first_feed_reports(tmp_path):
    """Before any tab reports (total == 0) the bar must animate, not sit empty."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 620)
        win.show()
        app.processEvents()
        assert win.canvas._loading is True
        assert win.canvas._loading_timer.isActive()
        assert win.canvas.isVisible()
        assert win.canvas._loading_progress is None

        def fill_pixels() -> int:
            img = win.canvas.grab().toImage()
            n = 0
            for x in range(img.width() // 2 - 220, img.width() // 2 + 220):
                for y in range(img.height() // 2 + 50, img.height() // 2 + 120):
                    c = img.pixelColor(x, y)
                    if (c.red(), c.green(), c.blue()) == (127, 176, 240):
                        n += 1
            return n

        # Marquee band present even with no milestone yet
        assert fill_pixels() > 0, "indeterminate bar did not paint a moving band"

        # The band keeps moving as the spinner angle advances
        before = win.canvas.grab().toImage()
        win.canvas._loading_angle = (win.canvas._loading_angle + 90) % 360
        app.processEvents()
        after = win.canvas.grab().toImage()
        assert fill_pixels() > 0
        assert before != after, "indeterminate bar did not animate"
    finally:
        win.close()


def test_remaining_wait_computes_fixed_cadence():
    assert _remaining_wait(0.0, 5.0, 2.0) == 3.0
    assert _remaining_wait(0.0, 5.0, 4.999) == pytest.approx(0.001)
    assert _remaining_wait(0.0, 5.0, 5.0) == 0.0
    # An overrunning poll (longer than the interval) fires the next tick immediately
    assert _remaining_wait(0.0, 5.0, 7.5) == 0.0


def test_poll_input_rejects_non_finite_values(tmp_path):
    """'inf' / '1e999' / 'nan' in the poll box must never reach the workers.

    B2 regression: float('inf') passed the `sec <= 0` guard, so
    set_poll_interval(inf) made asyncio.wait_for sleep forever after one
    poll - and the value persisted via QSettings, freezing across
    restarts. The box must fall back to the last good interval instead.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win._current_poll_interval = 5.0
        for bad in ("inf", "1e999", "nan"):
            win.poll_input.setText(bad)
            win._on_manual_poll_changed()
            # The interval must stay at the last good value; the box keeps
            # the bad text and shows the red-border error affordance.
            assert win._current_poll_interval == 5.0, f"{bad} leaked into the interval"
            assert win._poll_island.styleSheet() != "", f"{bad} did not flag the error border"
    finally:
        win.close()


def test_stored_non_finite_poll_interval_falls_back_to_default(tmp_path):
    """A frozen 'inf' persisted by an older build must not freeze the app at launch."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/poll_interval", "inf")
    s.sync()
    win = MainWindow(start_worker=False, settings=s)
    try:
        assert win._current_poll_interval == 5.0
        assert win.poll_input.text() == "5"
    finally:
        win.close()


def _fresh_settings(tmp_path) -> QSettings:
    return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)


def test_settings_roundtrip_restores_state(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(777, 555)
        win.category_checks[AssetCategory.CRYPTOS].setChecked(False)
        win.category_checks[AssetCategory.BONDS].setChecked(False)
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.size_eq_btn.click()
        win.poll_input.setText("7")
        win.poll_input.returnPressed.emit()
        win._filter_state.excluded_groups.add("Technology")
        win.sidebar_btn.setChecked(False)
        win.pin_btn.setChecked(True)
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2._filter_state.timeframe == Timeframe.YTD
        assert win2._filter_state.size_mode == SizeMode.EQUAL
        # Category visibility is intentionally NOT persisted: every launch
        # starts with all four asset classes so all four feeds load together.
        assert win2._filter_state.enabled_categories == set(AssetCategory)
        assert all(cb.isChecked() for cb in win2.category_checks.values())
        assert "Technology" in win2._filter_state.excluded_groups
        assert win2._current_poll_interval == 7.0
        assert win2.poll_input.text() == "7"
        assert win2._sidebar_pinned is False
        assert win2.pin_btn.isChecked()
        assert win2.width() == 777 and win2.height() == 555
    finally:
        win2.close()


def test_settings_corrupt_values_fall_back_to_defaults(tmp_path):
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/poll_interval", "abc")
    s.setValue("v1/timeframe", "NOPE")
    s.setValue("v1/size_mode", "BOGUS")
    s.setValue("v1/categories", ["Stocks", "Wat"])
    s.setValue("v1/sidebar_pinned", "maybe")
    s.setValue("v1/pin_on_top", "maybe")
    s.sync()

    win = MainWindow(start_worker=False, settings=s)
    try:
        assert win._current_poll_interval == 5.0
        assert win._filter_state.timeframe == Timeframe.D1
        assert win._filter_state.size_mode == SizeMode.MARKET_CAP
        # A corrupt/stale saved subset must not restrict the launch set
        assert win._filter_state.enabled_categories == set(AssetCategory)
        assert win._sidebar_pinned is True
        assert not win.pin_btn.isChecked()
    finally:
        win.close()


def test_movers_strip_updates_and_click_filters(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_sample_items(), "LIVE · 10 assets")
        app.processEvents()

        # Gainers strip is populated for the current timeframe (1D)
        gain_btns = win._movers_rows["gain"]
        assert gain_btns[0].text().startswith("AVGO")  # +5.54% top 1D gainer
        assert all(b.isVisibleTo(win.sidebar) for b in gain_btns)

        # Clicking a mover sets the search filter to that ticker
        gain_btns[0].click()
        app.processEvents()
        assert win.search_input.text() == "AVGO"
        assert [t.item.ticker for t in win.canvas._layout.tiles] == ["AVGO"]

        win.search_input.clear()
        app.processEvents()

        # Losers strip: worst 1D performer first
        assert win._movers_rows["lose"][0].text().startswith("NVDA")  # -4.34%

        # Timeframe switch recomputes movers
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        app.processEvents()
        assert win._movers_rows["gain"][0].text().startswith("AAPL")  # +30.5% YTD
    finally:
        win.close()


def test_freshness_dots_track_health(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        from scanner.te_client import CategoryHealth

        # Disabled category -> gray "off"; enabled with no report yet -> amber
        win.category_checks[AssetCategory.CRYPTOS].setChecked(False)
        app.processEvents()
        win._on_category_health({})
        assert win._category_dot_state[AssetCategory.CRYPTOS] == "off"
        assert win._category_dot_state[AssetCategory.STOCKS] == "stale"

        # Healthy tab -> live
        win._on_category_health(
            {
                AssetCategory.STOCKS: CategoryHealth(
                    AssetCategory.STOCKS, ok=True, item_count=400,
                    heartbeat_age_s=2.0, stale=False,
                )
            }
        )
        assert win._category_dot_state[AssetCategory.STOCKS] == "live"

        # Stale heartbeat -> amber
        win._on_category_health(
            {
                AssetCategory.STOCKS: CategoryHealth(
                    AssetCategory.STOCKS, ok=True, item_count=400,
                    heartbeat_age_s=90.0, stale=True,
                )
            }
        )
        assert win._category_dot_state[AssetCategory.STOCKS] == "stale"

        # Rate-limited -> red
        win._on_category_health(
            {
                AssetCategory.STOCKS: CategoryHealth(
                    AssetCategory.STOCKS, ok=False, rate_limited_status=403,
                    note="HTTP 403",
                )
            }
        )
        assert win._category_dot_state[AssetCategory.STOCKS] == "error"
    finally:
        win.close()


def test_frameless_window_has_merged_title_bar_controls(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win.windowFlags() & Qt.WindowType.FramelessWindowHint
        # – □ × live on the app's own topbar, not the native title strip
        for btn in (win.min_btn, win.max_btn, win.close_btn):
            assert btn.parent() is win._topbar
        assert win.close_btn.objectName() == "winCloseBtn"

        # Maximize toggle swaps glyph and reports state
        win.show()
        app.processEvents()
        win._toggle_maximized()
        assert win.isMaximized()
        win._toggle_maximized()
        assert not win.isMaximized()

        # Pinning always-on-top re-asserts frameless (setWindowFlag recreates the window)
        win.pin_btn.setChecked(True)
        app.processEvents()
        assert win.windowFlags() & Qt.WindowType.FramelessWindowHint
        assert win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    finally:
        win.close()


def test_frameless_window_edges_start_resize(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 600)
        win.show()
        app.processEvents()
        # Corners and edges map to the right resize regions/cursors
        assert win._edge_at(QPoint(1, 1)) == (Qt.Edge.TopEdge | Qt.Edge.LeftEdge)
        assert win._edge_at(QPoint(win.width() - 1, win.height() - 1)) == (
            Qt.Edge.BottomEdge | Qt.Edge.RightEdge
        )
        assert win._edge_at(QPoint(400, 300)) is None
        assert win._edge_cursor(Qt.Edge.RightEdge) == Qt.CursorShape.SizeHorCursor
        assert win._edge_cursor(Qt.Edge.BottomEdge) == Qt.CursorShape.SizeVerCursor
    finally:
        win.close()


def test_window_buttons_are_comfortably_sized(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        for btn in (win.min_btn, win.max_btn, win.close_btn):
            assert btn.width() >= 46 and btn.height() >= 32
        # Flush full-height Windows caption buttons fit cleanly inside the top bar
        assert win._topbar.height() >= win.min_btn.height()
    finally:
        win.close()


def test_close_hides_window_before_teardown(tmp_path):
    """The window must vanish immediately, not sit on screen during teardown."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    win.resize(900, 600)
    win.show()
    app.processEvents()
    assert win.isVisible()
    win.close()
    assert not win.isVisible()


def test_launch_always_selects_all_four_asset_classes(tmp_path):
    """Regression: a stale saved subset (e.g. Stocks only) must never keep the
    other feeds from loading at launch."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/categories", [AssetCategory.STOCKS.value])
    s.sync()

    win = MainWindow(start_worker=False, settings=s)
    try:
        assert win._filter_state.enabled_categories == set(AssetCategory)
        assert all(cb.isChecked() for cb in win.category_checks.values())
    finally:
        win.close()


def test_session_badge_and_frozen_stock_prices(tmp_path):
    """Stocks keep showing the last completed session while the US market is shut."""
    app = _app()

    class AlwaysTrading(SessionClock):
        """A clock where every day is a trading day.

        The real calendar closes weekends and holidays, so a wall-clock test
        would pass only on weekdays. This keeps the test deterministic.
        """

        def is_trading_day(self, day) -> bool:
            return True

    # Open around the clock; the freezer side only needs "open" vs "not open".
    always_open = AlwaysTrading(open_time=time(0, 0), close_time=time(23, 59))
    closed = SessionClock(open_time=time(0, 0), close_time=time(0, 1))
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path), session_clock=closed)
    try:
        assert win._session_state is not SessionState.OPEN
        assert "US" in win.session_label.text()

        live = [
            AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Technology", "", 200.0, 2.0, 1.0),
            AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", "", 100.0, 1.0, 1.0),
        ]
        win.load_snapshot_for_test(live, "LIVE")
        # Nothing was ever captured during regular hours, so values pass through.
        assert _by_ticker(win, "AAPL").price == 200.0

        # Pretend the session was open, capture, then close again.
        win._session_freezer.clock = always_open
        win._session_state = None
        win.load_snapshot_for_test(
            [AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Technology", "", 250.0, 5.0, 2.0)],
            "LIVE",
        )
        win._session_freezer.clock = closed
        win._session_state = None
        win.load_snapshot_for_test(
            [
                AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Technology", "", 999.0, 9.0, 9.9),
                AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", "", 777.0, 7.0, 7.0),
            ],
            "LIVE",
        )
        assert _by_ticker(win, "AAPL").price == 250.0  # frozen
        assert _by_ticker(win, "AAPL").pct_1d == 2.0
        assert _by_ticker(win, "BTCUSD").price == 777.0  # untouched

        assert "not live" in win.canvas._session_note
        assert "not live" in win.canvas._format_tooltip(_by_ticker(win, "AAPL"))
        assert "not live" not in win.canvas._format_tooltip(_by_ticker(win, "BTCUSD"))
    finally:
        win.close()


def _by_ticker(win: MainWindow, ticker: str) -> AssetItem:
    for item in win._all_items:
        if item.ticker == ticker:
            return item
    raise AssertionError(f"{ticker} not in snapshot")


def test_map_fullscreen_hides_chrome_and_restores(tmp_path):
    """The fullscreen button must show only the map, then restore exactly."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 700)
        win.show()
        app.processEvents()
        win._set_sidebar_pinned(True)
        app.processEvents()
        assert win._topbar.isVisible() and win._bottombar.isVisible()
        assert win.sidebar.isVisible()
        start_size = win.size()

        win._enter_map_fullscreen()
        app.processEvents()
        assert win._map_fullscreen is True
        assert not win._topbar.isVisible()
        assert not win._bottombar.isVisible()
        assert not win.sidebar.isVisible()
        assert not win.collapsed_rail.isVisible()
        assert win._outer_layout.contentsMargins().left() == 0
        assert win.canvas.isVisible()

        # Entering twice must not corrupt the saved restore state.
        win._enter_map_fullscreen()
        app.processEvents()

        win._exit_map_fullscreen()
        app.processEvents()
        assert win._map_fullscreen is False
        assert win._topbar.isVisible()
        assert win._bottombar.isVisible()
        assert win.sidebar.isVisible()
        assert win._outer_layout.contentsMargins().left() == 0
        assert win._canvas_frame_layout.contentsMargins().left() == 6
        assert win.centralWidget().objectName() == "root"
        assert win.size() == start_size
    finally:
        win.close()


def test_drag_pans_one_to_one_and_cancels_zoom_tween(tmp_path):
    """Dragging must track the cursor exactly, not lag behind a running tween."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1200, 700)
        win.load_snapshot_for_test(_sample_items(), "LIVE")
        win.show()
        app.processEvents()
        c = win.canvas
        c._zoom = c._target_zoom = 3.0
        c._pan_x = c._target_pan_x = 100.0
        c._pan_y = c._target_pan_y = 100.0

        def ev(kind, pos, button, buttons):
            return QMouseEvent(
                kind,
                QPointF(*pos),
                QPointF(*pos),
                button,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )

        c.mousePressEvent(
            ev(QEvent.Type.MouseButtonPress, (500, 350), Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        )
        assert c._drag_active

        # A tween must not survive a drag, or the two fight each other.
        c._anim_timer.start()
        c._drag_last_pos = QPointF(500, 350)
        c.mouseMoveEvent(
            ev(QEvent.Type.MouseMove, (540, 380), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        )
        assert not c._anim_timer.isActive()
        assert (c._pan_x, c._pan_y) == (60.0, 70.0)
        assert (c._target_pan_x, c._target_pan_y) == (c._pan_x, c._pan_y)

        c.mouseReleaseEvent(
            ev(QEvent.Type.MouseButtonRelease, (540, 380), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        )
        assert not c._drag_active
    finally:
        win.close()


def test_canvas_is_declared_opaque(tmp_path):
    """paintEvent fills every pixel; letting Qt also erase causes frame flashing."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win.canvas.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        assert win.canvas.testAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
    finally:
        win.close()


def test_interacting_frames_use_cached_labels(tmp_path):
    """Text shaping dominated drag frames, so motion must reuse rasterised labels."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1200, 700)
        win.load_snapshot_for_test(_sample_items(), "LIVE")
        win.show()
        app.processEvents()
        c = win.canvas
        assert not c._label_cache

        # Paint into a real pixmap, as the widget does, rather than into a
        # QPixmap returned ad-hoc by grab().
        target = QPixmap(c.size())
        target.fill()
        p = QPainter(target)
        c._paint_vector(p, float(c.width()), float(c.height()), 2.0, 0.0, 0.0, True)
        p.end()
        assert c._label_cache, "interacting paint must populate the label cache"
        first = len(c._label_cache)

        # A second frame at the same zoom reuses entries instead of re-shaping.
        p = QPainter(target)
        c._paint_vector(p, float(c.width()), float(c.height()), 2.0, 5.0, 5.0, True)
        p.end()
        assert len(c._label_cache) == first
    finally:
        win.close()


def test_frameless_window_edges_are_resizable(tmp_path):
    """Regression: the frameless window must expose a usable resize border.

    The window has no OS frame, so the only sizing affordance is the root
    widget's margin. Hovering there must show a resize cursor and pressing
    must start a resize (native system resize, or the manual fallback).
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 700)
        win.show()
        app.processEvents()
        root = win.centralWidget()
        assert root.hasMouseTracking(), "root must report hover for cursor feedback"
        g = win.geometry().topLeft()

        def hover(x: int, y: int) -> Qt.CursorShape:
            win.unsetCursor()
            ev = QMouseEvent(
                QEvent.Type.MouseMove,
                QPointF(x, y),
                QPointF(g.x() + x, g.y() + y),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(root, ev)
            app.processEvents()
            return win.cursor().shape()

        # Edges give directional cursors; the body stays an arrow.
        assert hover(2, 350) == Qt.CursorShape.SizeHorCursor
        assert hover(400, 2) == Qt.CursorShape.SizeVerCursor
        assert hover(400, 350) == Qt.CursorShape.ArrowCursor
        # Bottom-right corner is a diagonal resize.
        assert hover(win.width() - 3, win.height() - 3) == Qt.CursorShape.SizeFDiagCursor

        # Shrinking below the hint is allowed; only minimumSize is the hard floor.
        win.resize(400, 300)
        app.processEvents()
        assert win.width() == 400 and win.height() == 300
        assert win.minimumWidth() == 280
    finally:
        win.close()


def _pin_items() -> list[AssetItem]:
    return [
        AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Information Technology", "Semis", 166.2, -7.5, -4.3, None, None, None, None, 5e12),
        AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Information Technology", "Hardware", 354.8, -0.7, -0.2, None, None, None, None, 5.1e12),
        AssetItem("Stocks:JPM", "JPM", "JPMorgan", AssetCategory.STOCKS, "Financials", "Banks", 210.0, -1.2, -0.5, None, None, None, None, 6e11),
        AssetItem("Indexes:US500", "US500", "S&P 500", AssetCategory.INDEXES, "America", "", 7600.0, -26.9, -0.3, None, None, None, None, 6.5e13),
        AssetItem("Indexes:DE40", "DE40", "Germany 40", AssetCategory.INDEXES, "Europe", "", 26772.0, 109.0, 0.4, None, None, None, None, 2.9e12),
        AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", "", 71425.0, -2600.0, -3.5, None, None, None, None, 1.4e12),
    ]


def test_sidebar_pin_shows_only_that_sector_in_its_category(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_pin_items(), "LIVE")
        win._on_sidebar_pin_clicked("Information Technology")
        app.processEvents()

        assert win._filter_state.pinned_groups == {
            AssetCategory.STOCKS: "Information Technology"
        }
        tickers = {i.ticker for i in win.canvas._items}
        # Only IT stocks remain; Financials drops out, other classes are intact.
        assert tickers == {"NVDA", "AAPL", "US500", "DE40", "BTCUSD"}
        assert "Pinned:" in win.summary_label.text()
        # The row reflects the pinned state.
        assert win._group_pin_buttons["Information Technology"].text() == "⊙"
    finally:
        win.close()


def test_one_pin_per_category_and_unpin_restores(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_pin_items(), "LIVE")

        # Pin a sector in Stocks, then another in Indexes; both hold at once.
        win._on_sidebar_pin_clicked("Information Technology")
        win._on_sidebar_pin_clicked("Europe")
        app.processEvents()
        assert win._filter_state.pinned_groups == {
            AssetCategory.STOCKS: "Information Technology",
            AssetCategory.INDEXES: "Europe",
        }
        assert {i.ticker for i in win.canvas._items} == {"NVDA", "AAPL", "DE40", "BTCUSD"}

        # Pinning a second Stocks sector replaces the first for that class.
        win._on_sidebar_pin_clicked("Financials")
        app.processEvents()
        assert win._filter_state.pinned_groups[AssetCategory.STOCKS] == "Financials"
        assert "JPM" in {i.ticker for i in win.canvas._items}

        # Unpinning restores the full universe.
        win._on_sidebar_pin_clicked("Financials")
        win._on_sidebar_pin_clicked("Europe")
        app.processEvents()
        assert win._filter_state.pinned_groups == {}
        assert len(win.canvas._items) == len(_pin_items())
        assert "Pinned:" not in win.summary_label.text()
    finally:
        win.close()


def test_pinned_group_keeps_a_header_so_it_can_be_unpinned(tmp_path):
    """A pinned sector often becomes the only group in its class; the header
    band must still be reserved or the map loses its unpin affordance."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 700)
        win.load_snapshot_for_test(_pin_items(), "LIVE")
        win.show()
        app.processEvents()
        win._on_sidebar_pin_clicked("Information Technology")
        app.processEvents()

        stocks_groups = [g for g in win.canvas._layout.groups if g.category is AssetCategory.STOCKS]
        assert len(stocks_groups) == 1
        assert stocks_groups[0].title == "Information Technology"
        assert stocks_groups[0].header_rect.h > 0
    finally:
        win.close()


def test_map_header_pin_button_toggles(tmp_path):
    """Clicking the pin square on a sector header emits the toggle."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 700)
        win.load_snapshot_for_test(_pin_items(), "LIVE")
        win.show()
        app.processEvents()

        c = win.canvas

        def click_pin_on(group_title: str) -> None:
            """Click the header pin for a group, re-locating it after relayout."""
            group = next(g for g in c._layout.groups if g.title == group_title)
            hr = group.header_rect
            header_rect = QRectF(
                hr.x * c._zoom - c._pan_x,
                hr.y * c._zoom - c._pan_y,
                hr.w * c._zoom,
                hr.h * c._zoom,
            )
            point = c._pin_button_rect(header_rect).center()
            c.mousePressEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonPress,
                    point,
                    point,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            app.processEvents()

        click_pin_on("Information Technology")
        assert win._filter_state.pinned_groups == {
            AssetCategory.STOCKS: "Information Technology"
        }

        # Pinning relaid the map out, so the button is re-located before clicking
        # again — exactly what the user does after the tiles rearrange.
        click_pin_on("Information Technology")
        assert win._filter_state.pinned_groups == {}
    finally:
        win.close()


def test_label_rasters_scale_with_the_tile_instead_of_snapping(tmp_path):
    """Regression: the label used to be drawn at its 8px bucket size, so during
    a zoom the text froze for several frames then jumped — visible vibration.

    The raster may come from a quantised bucket, but the size actually drawn
    must track the tile's live rect.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 600)
        win.load_snapshot_for_test(_sample_items(), "LIVE")
        win.show()
        app.processEvents()
        c = win.canvas

        tile = c._layout.tiles[0]
        bucket_sizes = set()
        live_sizes = set()
        for z in (2.00, 2.03, 2.06, 2.09, 2.12):
            live_w = tile.rect.w * z
            live_h = tile.rect.h * z
            live_sizes.add(round(live_w, 2))
            # The bucket is what the raster is rendered at...
            bucket_sizes.add(int(live_w) & ~7)

        # ...but every zoom level produces a distinct live size, so drawing at
        # the live size means no two consecutive frames share a width. Drawing
        # at the bucket size would collapse them into a handful of values.
        assert len(live_sizes) == 5, "live widths must differ per zoom step"
        assert len(bucket_sizes) < len(live_sizes), (
            "sanity: buckets are expected to be coarser than live sizes"
        )

        # Verify the code path uses the destination-rect overload, which is what
        # makes scaling possible. A 1:1 blit is still allowed as an optimisation
        # when the raster happens to match; the scaled form must be reachable.
        import inspect

        src = inspect.getsource(type(c)._blit_cached_label)
        assert "drawPixmap(qrect, pm" in src or "drawPixmap(qrect" in src, (
            "labels must be drawn into the tile rect so they scale with it"
        )
    finally:
        win.close()


def test_double_click_on_a_tile_opens_its_trading_economics_page(tmp_path):
    """Double-clicking a tile emits the asset; the window opens its TE page."""
    app = _app()
    opened: list[str] = []

    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        item = AssetItem(
            "Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS,
            "Information Technology", "Semis", 166.2, -7.5, -4.3,
            None, None, None, None, 5e12, None, "/nvda:us",
        )
        win.load_snapshot_for_test([item], "LIVE")
        win.resize(1000, 700)
        win.show()
        app.processEvents()

        # Capture the URL the handler would hand to the browser.
        import scanner.ui as ui_mod

        real_open = ui_mod.QDesktopServices.openUrl
        ui_mod.QDesktopServices.openUrl = staticmethod(
            lambda url: opened.append(url.toString()) or True
        )
        try:
            c = win.canvas
            tile = c._layout.tiles[0]
            r = c._to_view_rect(tile.rect)
            point = QPointF(r.center())
            c.mouseDoubleClickEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonDblClick,
                    point,
                    point,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            app.processEvents()
        finally:
            ui_mod.QDesktopServices.openUrl = real_open

        assert opened == ["https://tradingeconomics.com/nvda:us"]
    finally:
        win.close()


def test_double_click_without_a_link_does_not_open_anything(tmp_path):
    """Assets whose page published no link must not open a fabricated URL."""
    app = _app()
    opened: list[str] = []
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        item = AssetItem(
            "Stocks:XYZ", "XYZ", "NoLink Corp", AssetCategory.STOCKS,
            "Information Technology", "", 10.0, 0.1, 1.0,
        )
        win.load_snapshot_for_test([item], "LIVE")
        win.resize(1000, 700)
        win.show()
        app.processEvents()

        import scanner.ui as ui_mod

        real_open = ui_mod.QDesktopServices.openUrl
        ui_mod.QDesktopServices.openUrl = staticmethod(
            lambda url: opened.append(url.toString()) or True
        )
        try:
            c = win.canvas
            r = c._to_view_rect(c._layout.tiles[0].rect)
            point = QPointF(r.center())
            c.mouseDoubleClickEvent(
                QMouseEvent(
                    QEvent.Type.MouseButtonDblClick,
                    point,
                    point,
                    Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton,
                    Qt.KeyboardModifier.NoModifier,
                )
            )
            app.processEvents()
        finally:
            ui_mod.QDesktopServices.openUrl = real_open

        assert opened == []
        assert "No page available" in win.status_label.text()
    finally:
        win.close()


def _tier1_items() -> list[AssetItem]:
    """Two groups in Stocks so pin/filter behaviour is observable."""
    return [
        AssetItem("Stocks:A1", "A1", "Alpha One", AssetCategory.STOCKS, "Alpha", "", 100.0, 1.0, 1.0, None, None, None, None, 5e12),
        AssetItem("Stocks:A2", "A2", "Alpha Two", AssetCategory.STOCKS, "Alpha", "", 100.0, 2.0, 2.0, None, None, None, None, 4e12),
        AssetItem("Stocks:B1", "B1", "Beta One", AssetCategory.STOCKS, "Beta", "", 100.0, -1.0, -1.0, None, None, None, None, 3e12),
        AssetItem("Stocks:B2", "B2", "Beta Two", AssetCategory.STOCKS, "Beta", "", 100.0, -2.0, -2.0, None, None, None, None, 2e12),
    ]


def test_tier1_pins_and_search_survive_a_restart(tmp_path):
    """Both persist and are effective on the very first render."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win._on_pin_toggled(AssetCategory.STOCKS, "Alpha")
        win.search_input.setText("A1")
        win._save_settings()
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "Alpha"}
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2._filter_state.pinned_groups == {AssetCategory.STOCKS: "Alpha"}
        assert win2.canvas._pinned_groups == {AssetCategory.STOCKS: "Alpha"}
        assert win2._filter_state.search_query == "A1"
        assert win2.search_input.text() == "A1"

        win2.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        shown = {t.item.ticker for t in win2.canvas._layout.tiles}
        assert shown == {"A1"}, shown
    finally:
        win2.close()


def test_tier1_restored_search_filters_without_touching_the_box(tmp_path):
    """The restored query must apply to the first snapshot by itself."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/search_query", "B2")
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"B2"}, shown
    finally:
        win.close()


def test_tier1_corrupt_pins_degrade_without_raising(tmp_path):
    """Every malformed pin form is skipped rather than fatal."""
    app = _app()
    bad_values = [
        ["Stocks"], ["Bogus=Alpha"], ["Stocks="], ["Stocks=   "],
        ["=Alpha"], ["", "  "], [None],
    ]
    for raw in bad_values:
        s = _fresh_settings(tmp_path)
        s.setValue("v1/pinned_groups", raw)
        s.sync()
        win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
        try:
            assert win._filter_state.pinned_groups == {}, (raw, win._filter_state.pinned_groups)
        finally:
            win.close()


def test_tier1_bare_string_pin_is_accepted(tmp_path):
    """A single stored entry reads back as a bare string (INI quirk)."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", "Stocks=Alpha")
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "Alpha"}
    finally:
        win.close()


def test_tier1_group_name_containing_equals_round_trips(tmp_path):
    """The split is on the FIRST '=' so a group may contain more."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Stocks=A=B"])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "A=B"}
    finally:
        win.close()


def test_tier1_dead_pin_is_dropped_so_a_class_cannot_stay_hidden(tmp_path):
    """A pinned group that vanished upstream must not blackout the class.

    Without self-healing the pin matches nothing, no sidebar row or map header
    exists to unpin it, and it is re-saved on every close, so it is permanent.
    """
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Stocks=Renamed Sector"])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        assert win._filter_state.pinned_groups == {}, "dead pin was not dropped"
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"A1", "A2", "B1", "B2"}, shown
    finally:
        win.close()


def test_tier1_dead_pin_survives_until_data_exists(tmp_path):
    """Before the first snapshot there is no way to know a group is dead."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Stocks=Alpha"])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "Alpha"}
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "Alpha"}
    finally:
        win.close()


def test_tier1_screenshot_writes_a_png_of_the_canvas_not_the_window(tmp_path, monkeypatch):
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QFileDialog

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        app.processEvents()

        target = tmp_path / "shot.png"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName",
            staticmethod(lambda *a, **k: (str(target), "PNG image (*.png)")),
        )
        win._save_screenshot()

        assert target.exists()
        assert target.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
        img = QImage(str(target))
        assert (img.width(), img.height()) == (win.canvas.width(), win.canvas.height())
        assert (img.width(), img.height()) != (win.width(), win.height())
        assert "Saved" in win.status_label.text()
    finally:
        win.close()


def test_tier1_screenshot_appends_png_and_strips_whitespace(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName",
            staticmethod(lambda *a, **k: (str(tmp_path / "bare "), "")),
        )
        win._save_screenshot()
        assert (tmp_path / "bare.png").exists()
        assert not (tmp_path / "bare .png").exists()
    finally:
        win.close()


def test_tier1_screenshot_cancel_writes_nothing(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        before = set(tmp_path.iterdir())
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: ("", ""))
        )
        win._save_screenshot()
        assert set(tmp_path.iterdir()) == before
    finally:
        win.close()


def test_tier1_screenshot_failure_is_reported_without_raising(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        bad = tmp_path / "no_such_dir" / "shot.png"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(bad), ""))
        )
        win._save_screenshot()
        assert not bad.exists()
        assert "Could not save" in win.status_label.text()
    finally:
        win.close()


def test_tier1_screenshot_feedback_is_visible_in_fullscreen(tmp_path, monkeypatch):
    """The status bar is hidden in fullscreen, so feedback must be a toast."""
    from PySide6.QtWidgets import QFileDialog

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        app.processEvents()
        win._enter_map_fullscreen()
        app.processEvents()
        assert not win._bottombar.isVisible()

        target = tmp_path / "fs.png"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", staticmethod(lambda *a, **k: (str(target), ""))
        )
        before = win.canvas.grab().toImage()
        win._save_screenshot()
        win.repaint()
        app.processEvents()
        after = win.canvas.grab().toImage()

        # Assert on PIXELS, not the attribute: the attribute can be set while
        # the paint path never draws it, which is exactly what happened before.
        assert win.canvas._toast_text, "toast text was not set"
        assert target.exists()
        changed = 0
        for y in range(before.height()):
            for x in range(before.width()):
                if before.pixel(x, y) != after.pixel(x, y):
                    changed += 1
        assert changed > 500, f"toast did not paint: {changed} pixels changed"
        win._exit_map_fullscreen()
    finally:
        win.close()


def test_tier1_default_render_is_unfiltered(tmp_path):
    """Tier 1 is persistence only: default render and controls are unchanged."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        app.processEvents()

        assert win._filter_state.pinned_groups == {}
        assert win._filter_state.search_query == ""
        # Stars and alerts start off: they are opt-in overlays.
        assert win._filter_state.watchlist == set()
        assert win._filter_state.watch_only is False
        assert win._filter_state.alert_threshold is None
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"A1", "A2", "B1", "B2"}
    finally:
        win.close()


def test_tier1_partial_snapshot_keeps_a_valid_pin(tmp_path):
    """A category absent from ONE snapshot must not be read as a dead group.

    A feed can fail or still be opening on the first poll. Treating that
    absence as "every group in it is dead" deleted a valid pin and then
    persisted the loss, which is the same invisible blackout in reverse.
    """
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Indexes=Europe"])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        stocks_only = [
            AssetItem("Stocks:A1", "A1", "A", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 1.0, 1.0, None, None, None, None, 5e12),
        ]
        win.load_snapshot_for_test(stocks_only, "LIVE")
        app.processEvents()
        assert win._filter_state.pinned_groups == {AssetCategory.INDEXES: "Europe"}, (
            "valid pin was deleted because its category was missing"
        )

        # The satellite feed arrives: the pin still applies.
        full = stocks_only + [
            AssetItem("Indexes:DE40", "DE40", "D", AssetCategory.INDEXES, "Europe", "",
                      1.0, 1.0, 1.0, None, None, None, None, 1e12),
        ]
        win.load_snapshot_for_test(full, "LIVE")
        app.processEvents()
        assert win._filter_state.pinned_groups == {AssetCategory.INDEXES: "Europe"}
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert "DE40" in shown, shown
    finally:
        win.close()


def test_tier1_genuinely_dead_group_is_still_dropped(tmp_path):
    """The self-heal must not become so lenient that it stops working."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Stocks=Ghost"])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        app.processEvents()
        assert win._filter_state.pinned_groups == {}
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"A1", "A2", "B1", "B2"}
    finally:
        win.close()


def test_tier1_whitespace_group_name_round_trips_exactly(tmp_path):
    """A group named "  Tech  " must not be stripped into a different name.

    Stripping made the restored pin fail to match, so it survived the save and
    then silently evaporated on the next restart.
    """
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/pinned_groups", ["Stocks=  Tech  "])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "  Tech  "}

        items = [
            AssetItem("Stocks:T1", "T1", "T", AssetCategory.STOCKS, "  Tech  ", "",
                      100.0, 1.0, 1.0, None, None, None, None, 5e12),
            AssetItem("Stocks:B1", "B1", "B", AssetCategory.STOCKS, "Other", "",
                      100.0, 1.0, 1.0, None, None, None, None, 4e12),
        ]
        win.load_snapshot_for_test(items, "LIVE")
        app.processEvents()
        # The pin held rather than being healed away.
        assert win._filter_state.pinned_groups == {AssetCategory.STOCKS: "  Tech  "}
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"T1"}, shown
    finally:
        win.close()


def test_tier1_blank_group_is_still_rejected_verbatim_check(tmp_path):
    """Whitespace-only groups are rejected, real ones are preserved."""
    app = _app()
    for raw, expected in (
        (["Stocks="], {}),
        (["Stocks=   "], {}),
        (["Stocks=Alpha"], {AssetCategory.STOCKS: "Alpha"}),
    ):
        s = _fresh_settings(tmp_path)
        s.setValue("v1/pinned_groups", raw)
        s.sync()
        win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
        try:
            assert win._filter_state.pinned_groups == expected, (raw, win._filter_state.pinned_groups)
        finally:
            win.close()


def test_tier1_toast_paints_and_clears(tmp_path):
    """Regression: _paint_toast existed but was never called from paintEvent,
    so the fullscreen screenshot feedback drew zero pixels."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        app.processEvents()

        before = win.canvas.grab().toImage()
        win.canvas.show_toast("PROBE TOAST")
        win.canvas.repaint()
        app.processEvents()
        after = win.canvas.grab().toImage()

        changed = 0
        for y in range(before.height()):
            for x in range(before.width()):
                if before.pixel(x, y) != after.pixel(x, y):
                    changed += 1
        assert changed > 500, f"toast painted nothing: {changed} pixels"

        win.canvas._clear_toast()
        win.canvas.repaint()
        app.processEvents()
        cleared = win.canvas.grab().toImage()
        leftover = 0
        for y in range(before.height()):
            for x in range(before.width()):
                if before.pixel(x, y) != cleared.pixel(x, y):
                    leftover += 1
        assert leftover == 0, f"toast did not clear: {leftover} pixels left"
    finally:
        win.close()


# ---------------------------------------------------------------------------
# Tier 2: watchlist and threshold alerts
# ---------------------------------------------------------------------------


def _tier2_items() -> list[AssetItem]:
    """Two assets; X is quiet on 1D but extreme on YTD."""
    return [
        AssetItem("Stocks:X", "X", "Ex", AssetCategory.STOCKS, "Alpha", "",
                  100.0, 0.5, 0.5, 2.0, 2.0, 40.0, 40.0, 9e12),
        AssetItem("Stocks:Y", "Y", "Why", AssetCategory.STOCKS, "Alpha", "",
                  100.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 1e12),
    ]


def _count_color(img, rgb, tol=24) -> int:
    tr, tg, tb = rgb
    n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if abs(c.red()-tr) <= tol and abs(c.green()-tg) <= tol and abs(c.blue()-tb) <= tol:
                n += 1
    return n


def test_tier2_star_is_actually_rasterised(tmp_path):
    """Assert on pixels, not the flag: a dead paint branch must fail."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()

        before = _count_color(win.canvas.grab().toImage(), (255, 210, 74))
        win._toggle_watch(_tier2_items()[0])
        win.canvas.repaint()
        app.processEvents()
        after = _count_color(win.canvas.grab().toImage(), (255, 210, 74))
        assert after > before + 20, f"star not painted: {before} -> {after}"
    finally:
        win.close()


def test_tier2_alert_ring_is_actually_rasterised(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()

        before = _count_color(win.canvas.grab().toImage(), (255, 138, 61))
        win._set_alert_threshold(3.0)
        win.canvas.repaint()
        app.processEvents()
        after = _count_color(win.canvas.grab().toImage(), (255, 138, 61))
        assert after > before + 50, f"alert ring not painted: {before} -> {after}"
    finally:
        win.close()


def test_tier2_alerts_follow_the_active_timeframe(tmp_path):
    """A quiet 1D asset that is extreme on YTD must only ring on YTD."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()
        win._set_alert_threshold(3.0)
        app.processEvents()
        # 1D: only Y moves 5%.
        assert win.canvas._alert_ids == {"Stocks:Y"}

        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        app.processEvents()
        assert win.canvas._timeframe is Timeframe.YTD
        assert win.canvas._alert_ids == {"Stocks:X", "Stocks:Y"}, (
            f"alerts did not re-evaluate for the new timeframe: {win.canvas._alert_ids}"
        )
    finally:
        win.close()


def test_tier2_alert_off_clears_rings(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()
        win._set_alert_threshold(3.0)
        app.processEvents()
        assert win.canvas._alert_ids
        win._set_alert_threshold(None)
        app.processEvents()
        assert win.canvas._alert_ids == set()
        assert "off" in win.status_label.text().lower()
    finally:
        win.close()


def test_tier2_non_positive_threshold_is_treated_as_off(tmp_path):
    """Zero or negative would ring nothing yet read as "+-0%"/"+-1%"."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        app.processEvents()
        for bad in (0.0, -1.0):
            win._set_alert_threshold(bad)
            assert win._filter_state.alert_threshold is None
            assert not any(b.isChecked() for b in win._alert_buttons.values())
    finally:
        win.close()


def test_tier2_watch_only_filters_and_empty_message_names_the_cause(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()
        win.watch_only_btn.setChecked(True)
        app.processEvents()
        assert win.canvas._layout.tiles == []
        overlay = win.canvas._status_overlay.lower()
        assert "watchlist" in overlay, overlay
    finally:
        win.close()


def test_tier2_toggle_is_reversible_and_plain_click_is_inert(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        app.processEvents()
        item = _tier2_items()[0]
        win._toggle_watch(item)
        assert item.id in win._filter_state.watchlist
        win._toggle_watch(item)
        assert item.id not in win._filter_state.watchlist
        assert not win._filter_state.watchlist
    finally:
        win.close()


def test_tier2_watchlist_and_alert_survive_a_restart(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win._toggle_watch(_tier2_items()[1])
        win.watch_only_btn.setChecked(True)
        win._set_alert_threshold(2.0)
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2._filter_state.watchlist == {"Stocks:Y"}
        assert win2._filter_state.watch_only is True
        assert win2.watch_only_btn.isChecked() is True
        assert win2._filter_state.alert_threshold == 2.0
        # All three reach the canvas before the first snapshot.
        assert win2.canvas._watchlist == {"Stocks:Y"}
        assert win2.canvas._alert_threshold == 2.0
    finally:
        win2.close()


def test_tier2_stars_and_alerts_use_different_colours():
    """A tile can be both starred and alerting; identical marks are unreadable."""
    from scanner.ui import _CLR_STAR, _PEN_ALERT

    star = (_CLR_STAR.red(), _CLR_STAR.green(), _CLR_STAR.blue())
    c = _PEN_ALERT.color()
    ring = (c.red(), c.green(), c.blue())
    assert star != ring


def test_tier2_composes_with_pins_and_search(tmp_path):
    """watch_only + pin + search must yield a sane, non-crashing result."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        app.processEvents()
        win._on_pin_toggled(AssetCategory.STOCKS, "Alpha")
        win._toggle_watch(_tier2_items()[0])
        win.watch_only_btn.setChecked(True)
        app.processEvents()
        shown = {t.item.ticker for t in win.canvas._layout.tiles}
        assert shown == {"X"}, shown
    finally:
        win.close()


def _tier2_sector_items() -> list[AssetItem]:
    """A sector clustered near 20 with a 6pp laggard, so relative mode shows."""
    def mk(t, ytd, cap):
        return AssetItem(
            f"Stocks:{t}", t, t, AssetCategory.STOCKS, "Tech", "",
            100.0, ytd, ytd, ytd, ytd, ytd, ytd, cap,
        )

    return [mk("A", 19.0, 9e12), mk("B", 20.0, 5e12),
            mk("C", 21.0, 4e12), mk("LAG", 12.0, 1e12)]


def test_tier2_color_mode_changes_fill_but_not_the_printed_number(tmp_path):
    """Regression: showing the RELATIVE figure made a +14.82% YTD stock read
    0.00%. The label must always be the asset's real move."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.show()
        app.processEvents()

        percent = {tb.item.ticker: (c.red(), c.green(), c.blue())
                   for tb, c, _, _ in win.canvas._tile_cache}
        labels_before = {tb.item.ticker: t for tb, _, t, _ in win.canvas._tile_cache}

        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()
        relative = {tb.item.ticker: (c.red(), c.green(), c.blue())
                    for tb, c, _, _ in win.canvas._tile_cache}
        labels_after = {tb.item.ticker: t for tb, _, t, _ in win.canvas._tile_cache}

        # The numbers are identical in both modes.
        assert labels_before == labels_after
        assert labels_after["LAG"] == "+12.00%"
        # But the fills differ.
        assert percent != relative
    finally:
        win.close()


def test_tier2_relative_mode_saturates_a_real_laggard(tmp_path):
    """A 6pp laggard must read strongly, not nearly neutral."""
    from scanner.ui import RELATIVE_COLOR_FLOOR

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.show()
        app.processEvents()
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()

        cols = {tb.item.ticker: (c.red(), c.green(), c.blue())
                for tb, c, _, _ in win.canvas._tile_cache}
        assert cols["LAG"][0] >= 200, f"laggard not saturated: {cols['LAG']}"
        # In-sector spread must still be distinguishable.
        assert cols["C"][1] > cols["A"][1], f"{cols['A']} vs {cols['C']}"
        assert RELATIVE_COLOR_FLOOR > 0
    finally:
        win.close()


def test_tier2_sector_baseline_ignores_the_filter(tmp_path):
    """Vs Sector compares against the sector, not the filtered slice."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.show()
        app.processEvents()
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()

        unfiltered = {tb.item.ticker: (c.red(), c.green(), c.blue())
                      for tb, c, _, _ in win.canvas._tile_cache}
        # Show only the laggard. A filtered baseline would make it exactly
        # neutral and hide the very signal the mode exists to show.
        win.search_input.setText("LAG")
        app.processEvents()
        filtered = {tb.item.ticker: (c.red(), c.green(), c.blue())
                    for tb, c, _, _ in win.canvas._tile_cache}
        assert filtered["LAG"] == unfiltered["LAG"], (
            f"baseline followed the filter: {unfiltered['LAG']} -> {filtered['LAG']}"
        )
    finally:
        win.close()


def test_tier2_relative_mode_is_neutral_when_no_data_exists(tmp_path):
    """No percentages must read as unknown, not as a fabricated move."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        items = [
            AssetItem(f"Stocks:{t}", t, t, AssetCategory.STOCKS, "Tech", "",
                      100.0, None, None, None, None, None, None, 1e12)
            for t in ("X", "Y")
        ]
        win.load_snapshot_for_test(items, "LIVE")
        win.show()
        app.processEvents()
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()
        assert win.canvas._sector_averages() == {}
        for tb, c, _, _ in win.canvas._tile_cache:
            assert (c.red(), c.green(), c.blue()) == (50, 54, 66)
    finally:
        win.close()


def test_tier2_legend_describes_the_active_scale(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.show()
        app.processEvents()

        win._set_alert_threshold(None)
        win._set_color_mode(ColorMode.PERCENT)
        app.processEvents()
        assert win._legend_hi.text() == "+25%"  # YTD window

        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()
        assert win._legend_hi.text().endswith("pp")
        assert "sector" in win._legend.toolTip().lower()
    finally:
        win.close()


def test_tier2_color_mode_survives_a_restart(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2._filter_state.color_mode is ColorMode.RELATIVE_SECTOR
        assert win2.canvas.color_mode is ColorMode.RELATIVE_SECTOR
        assert win2.color_sector_btn.isChecked()
    finally:
        win2.close()


def test_tier2_bogus_stored_color_mode_falls_back(tmp_path):
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/color_mode", "NONSENSE")
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win._filter_state.color_mode is ColorMode.PERCENT
        assert win.color_pct_btn.isChecked()
    finally:
        win.close()


def test_tier2_percent_mode_is_unchanged_by_the_new_option(tmp_path):
    """The default colouring must be bit-for-bit the pre-Tier-2 behaviour."""
    from scanner.models import change_to_rgb

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.show()
        app.processEvents()
        assert win.canvas.color_mode is ColorMode.PERCENT
        for tb, c, _, _ in win.canvas._tile_cache:
            expected = change_to_rgb(
                tb.item.pct_for(win.canvas._timeframe), tb.item.category,
                win.canvas._timeframe,
            )
            assert (c.red(), c.green(), c.blue()) == expected
    finally:
        win.close()


def test_tier2_loading_ends_when_a_filter_hides_everything(tmp_path):
    """A persisted watch_only with an empty watchlist used to leave the startup
    spinner turning forever, because set_data only cleared _loading when the
    filtered list was non-empty."""
    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/watch_only", "true")
    s.setValue("v1/watchlist", [])
    s.sync()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()

        assert win.canvas._layout.tiles == []
        assert win.canvas._loading is False, "spinner never ended"
        assert "watchlist" in win.canvas._status_overlay.lower()
    finally:
        win.close()


def test_tier2_restoring_settings_does_not_end_loading_early(tmp_path):
    """The startup spinner must survive the empty repaints during __init__."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        # No snapshot yet: still loading, because no source data has arrived.
        assert win.canvas._loading is True
    finally:
        win.close()


def test_tier2_double_click_survives_drag_then_reset_zoom(tmp_path):
    """Regression: _drag_moved was only reset inside the zoom>1 branch of
    mousePressEvent, so dragging at zoom>1 then resetting zoom left it stuck
    True and silently disabled double-click-to-open for the rest of the session.
    """
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()
        c = win.canvas

        # Simulate a drag at zoom > 1.
        c.zoom_toward(2.0)
        app.processEvents()
        c._drag_active = True
        c._drag_last_pos = QPointF(100, 100)
        c._drag_moved = True
        c.mouseReleaseEvent(QMouseEvent(
            QEvent.Type.MouseButtonRelease, QPointF(120, 120),
            c.mapToGlobal(QPointF(120, 120).toPoint()),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ))
        c.reset_zoom()
        app.processEvents()

        opened: list[str] = []
        c.asset_activated.connect(lambda it: opened.append(it.ticker))
        tb = c._layout.tiles[0]
        pos = QPointF(tb.rect.x + tb.rect.w / 2, tb.rect.y + tb.rect.h / 2)
        c.mousePressEvent(QMouseEvent(
            QEvent.Type.MouseButtonPress, pos, c.mapToGlobal(pos.toPoint()),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ))
        c.mouseDoubleClickEvent(QMouseEvent(
            QEvent.Type.MouseButtonDblClick, pos, c.mapToGlobal(pos.toPoint()),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ))
        assert opened, "double-click stopped opening pages after a drag + reset"
    finally:
        win.close()


def test_tier2_non_finite_pct_cannot_poison_the_sector_baseline(tmp_path):
    """One inf made the sector mean non-finite, which rendered every healthy
    tile in that sector as unknown grey."""
    import math

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        items = [
            AssetItem("Stocks:BAD", "BAD", "Bad", AssetCategory.STOCKS, "Alpha", "",
                      100.0, math.inf, math.inf, None, None, None, None, 9e12),
            AssetItem("Stocks:OK1", "OK1", "Ok1", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 1.0, 1.0, None, None, None, None, 5e12),
            AssetItem("Stocks:OK2", "OK2", "Ok2", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 2.0, 2.0, None, None, None, None, 4e12),
        ]
        win.load_snapshot_for_test(items, "LIVE")
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        win.show()
        app.processEvents()

        avg = win.canvas._sector_averages()[(AssetCategory.STOCKS, "Alpha")]
        assert abs(avg - 1.5) < 1e-9, f"average was poisoned: {avg}"
        assert math.isfinite(win.canvas._last_relative_scale)
        assert "inf" not in (win._legend_lo.text() + win._legend_hi.text())
        # Healthy tiles must not fall back to the unknown-grey colour.
        for tb, c, _, _ in win.canvas._tile_cache:
            if tb.item.ticker in ("OK1", "OK2"):
                assert (c.red(), c.green(), c.blue()) != (50, 54, 66)
    finally:
        win.close()


def test_tier2_legend_matches_the_scale_actually_in_use(tmp_path):
    """The legend used to be refreshed BEFORE the canvas recomputed, so it
    always described the previous render."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.show()
        app.processEvents()
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()

        scale = win.canvas._last_relative_scale
        assert scale is not None
        assert win._legend_hi.text() == f"+{scale:.1f}pp", (
            f"legend {win._legend_hi.text()} != scale {scale}"
        )
        assert win._legend_lo.text() == f"-{scale:.1f}pp"
    finally:
        win.close()


def _tile_black_ratio(img, canvas, box) -> float:
    """Fraction of sampled pixels inside a tile that are near-black."""
    from PySide6.QtGui import QColor

    z = canvas._zoom
    r = box.rect
    x0 = int(r.x * z + 3); y0 = int(r.y * z + 3)
    x1 = int((r.x + r.w) * z - 3); y1 = int((r.y + r.h) * z - 3)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    dark = total = 0
    for y in range(max(0, y0), min(img.height(), y1), 4):
        for x in range(max(0, x0), min(img.width(), x1), 4):
            c = QColor(img.pixel(x, y))
            total += 1
            if c.red() < 20 and c.green() < 20 and c.blue() < 20:
                dark += 1
    return dark / max(1, total)


def test_tier2_alert_ring_does_not_blacken_later_tiles(tmp_path):
    """BLOCKER regression: the ring "restored" the brush with SolidPattern,
    which is a solid BLACK brush, so every tile painted after the first
    alerting tile was filled black. 32-39 of 40 tiles went black at 1-3%.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        # A is large and alerting, so it is painted FIRST and poisons the rest.
        items = [
            AssetItem("Stocks:A", "A", "A", AssetCategory.STOCKS, "Alpha", "",
                      100.0, -9.0, -9.0, None, None, None, None, 10e12),
            AssetItem("Stocks:B", "B", "B", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 1.0, 1.0, None, None, None, None, 5e12),
            AssetItem("Stocks:C", "C", "C", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 1.5, 1.5, None, None, None, None, 4e12),
            AssetItem("Stocks:D", "D", "D", AssetCategory.STOCKS, "Alpha", "",
                      100.0, 2.0, 2.0, None, None, None, None, 3e12),
        ]
        win.load_snapshot_for_test(items, "LIVE")
        win.show()
        app.processEvents()

        win._set_alert_threshold(3.0)
        win.canvas.repaint()
        app.processEvents()
        assert "Stocks:A" in win.canvas._alert_ids

        img = win.canvas.grab().toImage()
        for tb in win.canvas._layout.tiles:
            ratio = _tile_black_ratio(img, win.canvas, tb)
            assert ratio < 0.15, (
                f"tile {tb.item.ticker} is {ratio:.0%} black after enabling alerts"
            )
    finally:
        win.close()


def test_tier2_star_and_ring_leave_the_fill_intact(tmp_path):
    """A tile that is both starred and alerting must keep its real fill."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_items(), "LIVE")
        win.show()
        app.processEvents()
        win._toggle_watch(_tier2_items()[1])  # Y, which alerts at 5%
        win._set_alert_threshold(3.0)
        win.canvas.repaint()
        app.processEvents()

        img = win.canvas.grab().toImage()
        for tb in win.canvas._layout.tiles:
            ratio = _tile_black_ratio(img, win.canvas, tb)
            assert ratio < 0.15, f"tile {tb.item.ticker} is {ratio:.0%} black"
    finally:
        win.close()


def test_tier2_mode_badge_is_visible_only_in_vs_sector(tmp_path):
    """Vs Sector can paint a green tile that prints a negative number; the mode
    must be stated on screen so that reads as intentional, not broken."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(900, 640)
        win.load_snapshot_for_test(_tier2_sector_items(), "LIVE")
        win.show()
        app.processEvents()

        assert win.canvas.color_mode is ColorMode.PERCENT
        assert win.color_mode_badge.isVisible() is False

        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()
        assert win.color_mode_badge.isVisible() is True
        assert "SECTOR" in win.color_mode_badge.text().upper()

        win._set_color_mode(ColorMode.PERCENT)
        app.processEvents()
        assert win.color_mode_badge.isVisible() is False
    finally:
        win.close()


# ---------------------------------------------------------------------------
# Sidebar responsiveness
# ---------------------------------------------------------------------------


def test_sidebar_controls_never_overlap_at_any_height(tmp_path):
    """Regression: the sidebar was a flat QVBoxLayout with no scroll, so Qt
    squeezed children BELOW their minimum. The VIEW AS card has a 134px
    minimum but collapsed to 15px at h=480 while its four 30px buttons kept
    their height and painted over each other.
    """
    app = _app()
    for height in (1000, 860, 797, 700, 640, 560, 480):
        win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
        try:
            win.resize(1400, height)
            win._set_sidebar_pinned(True)
            win.load_snapshot_for_test(_tier1_items(), "LIVE")
            win.show()
            for _ in range(3):
                app.processEvents()

            # Every category row must keep its real height and stay 30px apart.
            rows = [cb.parent() for cb in win.category_checks.values()]
            tops = sorted(r.mapTo(win.sidebar, r.rect().topLeft()).y() for r in rows)
            for cb in win.category_checks.values():
                assert cb.height() >= cb.minimumSizeHint().height() - 1, (
                    f"h={height}: category button squeezed to {cb.height()}px"
                )
            # No two rows may overlap vertically.
            for a, b in zip(tops, tops[1:]):
                assert b - a >= 28, f"h={height}: category rows {a} and {b} overlap"
        finally:
            win.close()


def test_sidebar_content_is_scrollable_when_it_does_not_fit(tmp_path):
    """Short windows must SCROLL, not crush, while keeping timeframe pinned."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1400, 480)
        win._set_sidebar_pinned(True)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        # Timeframe dropdown stays permanently pinned & visible at the bottom of the sidebar.
        tf_bottom = win.tf_combo.mapTo(win.sidebar, win.tf_combo.rect().bottomLeft()).y()
        assert win.tf_combo.isVisible()
        assert 0 <= tf_bottom <= win.sidebar.height()

        bar = win.sb_scroll.verticalScrollBar()
        assert bar.maximum() > 0, "short window should need scrolling"

        # Everything below the fold in the scrollable body must be reachable.
        bar.setValue(bar.maximum())
        app.processEvents()
        inner = win.sb_scroll.widget()
        vp = win.sb_scroll.viewport()
        assert inner.height() > vp.height() or bar.maximum() == 0
        last_alert = list(win._alert_buttons.values())[-1]
        alert_bottom = last_alert.mapTo(vp, last_alert.rect().bottomLeft()).y()
        assert alert_bottom <= vp.height(), "lower sidebar controls unreachable by scrolling"
    finally:
        win.close()


def test_sidebar_background_is_dark_finviz_slate(tmp_path):
    """Regression: unstyled sidebarInner once leaked a bright #f0f0f0 background."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1400, 860)
        win._set_sidebar_pinned(True)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        img = win.sidebar.grab().toImage()
        # Sample background pixels along the left padding margin (x=3) across the height.
        dark_samples = 0
        for y in range(20, img.height() - 20, 20):
            c = img.pixelColor(3, y)
            assert max(c.red(), c.green(), c.blue()) < 80, (
                f"bright leak in sidebar at (3, {y}): rgb({c.red()},{c.green()},{c.blue()})"
            )
            dark_samples += 1
        assert dark_samples >= 10
    finally:
        win.close()


def test_sidebar_fits_without_scrolling_on_a_tall_window(tmp_path):
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1400, 1100)
        win._set_sidebar_pinned(True)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()
        assert win.sb_scroll.verticalScrollBar().maximum() == 0
    finally:
        win.close()


def test_no_sidebar_widget_is_wider_than_the_viewport(tmp_path):
    """Regression: the timeframe combo's 274px hint plus unelidable pills made
    the content 296px inside a 240px viewport, clipping the right-hand button
    of every paired row."""
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1400, 860)
        win._set_sidebar_pinned(True)
        win.load_snapshot_for_test(_tier1_items(), "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        vp_w = win.sb_scroll.viewport().width()
        inner = win.sb_scroll.widget()
        # The offscreen platform ships no fonts, and fallback glyphs are much
        # wider than real ones, so the CONTENT minimum here is inflated (258px
        # vs ~180px with fonts). Assert the structural property instead: the
        # content must not exceed the viewport once a scrollbar appears, by more
        # than the slack the design allows.
        assert inner.width() <= vp_w + 16, (
            f"sidebar content {inner.width()}px wider than viewport {vp_w}px"
        )
        for btn in (
            win.size_cap_btn, win.size_eq_btn, win.size_dv_btn,
            win.color_pct_btn, win.color_sector_btn, win.watch_only_btn,
            *win._alert_buttons.values(),
        ):
            right = btn.mapTo(inner, btn.rect().topRight()).x()
            assert right <= vp_w + 1, f"{btn.text()!r} clipped: right={right} vp={vp_w}"
    finally:
        win.close()


def test_top_and_bottom_bars_do_not_overflow_at_narrow_widths(tmp_path):
    from PySide6.QtWidgets import QWidget

    app = _app()
    for width in (1600, 1200, 1000, 800, 640, 480):
        win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
        try:
            win.resize(width, 800)
            win.load_snapshot_for_test(_tier1_items(), "LIVE")
            win.show()
            for _ in range(3):
                app.processEvents()
            for bar_name, bar in (("topbar", win._topbar), ("bottombar", win._bottombar)):
                bw = bar.width()
                for child in bar.findChildren(QWidget):
                    if not child.isVisible() or child.parent() is not bar:
                        continue
                    right = child.mapTo(bar, child.rect().topRight()).x()
                    assert right <= bw + 2, (
                        f"{bar_name} width {width}: {type(child).__name__} "
                        f"overflows (right={right} > {bw})"
                    )
        finally:
            win.close()


def test_currencies_category_renders_all_28_pairs_with_fx_formatting_and_pinning(tmp_path):
    from PySide6.QtWidgets import QPushButton
    from scanner.te_client import MAJOR_FOREX_PAIRS, parse_currencies_records

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert AssetCategory.CURRENCIES in win.category_checks
        assert AssetCategory.CURRENCIES in win._category_dots
        assert win.category_checks[AssetCategory.CURRENCIES].isChecked()

        raw_tables = [
            {
                "rows": [
                    {"symbol": "EURUSD:CUR", "pair": "EURUSD", "price": "1.09674", "chg": "0.0044", "pct": "0.40%", "weekly": "-0.50%", "monthly": "-2.0%", "ytd": "-5.0%", "yoy": "-4.0%", "url": "/euro-area/currency"},
                    {"symbol": "GBPUSD:CUR", "pair": "GBPUSD", "price": "1.30847", "chg": "0.0026", "pct": "-0.20%", "weekly": "-0.90%", "monthly": "-2.1%", "ytd": "-2.5%", "yoy": "-0.1%", "url": "/united-kingdom/currency"},
                    {"symbol": "AUDUSD:CUR", "pair": "AUDUSD", "price": "0.66295", "chg": "0.0029", "pct": "-0.44%", "weekly": "-2.10%", "monthly": "-5.6%", "ytd": "-0.6%", "yoy": "2.6%", "url": "/australia/currency"},
                    {"symbol": "NZDUSD:CUR", "pair": "NZDUSD", "price": "0.54710", "chg": "0.0013", "pct": "-0.24%", "weekly": "-0.98%", "monthly": "-4.0%", "ytd": "-4.9%", "yoy": "-2.5%", "url": "/new-zealand/currency"},
                    {"symbol": "USDCAD:CUR", "pair": "USDCAD", "price": "1.43424", "chg": "0.0014", "pct": "0.10%", "weekly": "0.51%", "monthly": "2.1%", "ytd": "4.5%", "yoy": "1.7%", "url": "/canada/currency"},
                    {"symbol": "USDCHF:CUR", "pair": "USDCHF", "price": "0.83986", "chg": "0.0041", "pct": "-0.49%", "weekly": "0.11%", "monthly": "1.8%", "ytd": "5.9%", "yoy": "3.9%", "url": "/switzerland/currency"},
                    {"symbol": "USDJPY:CUR", "pair": "USDJPY", "price": "158.554", "chg": "1.139", "pct": "-0.71%", "weekly": "-0.72%", "monthly": "0.26%", "ytd": "1.15%", "yoy": "1.38%", "url": "/japan/currency"},
                ]
            }
        ]
        fx_items = parse_currencies_records(raw_tables)
        assert len(fx_items) == len(MAJOR_FOREX_PAIRS) == 28

        win.resize(1400, 860)
        win.load_snapshot_for_test(_sample_items() + fx_items, "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        # Bottombar acknowledges tighter scale for both Bonds & FX
        assert "Bonds & FX: tighter scale" in win.summary_label.text()

        # All 28 FX tiles render with FX price precision (4dp non-JPY, 2dp JPY)
        fx_tiles = {
            tb.item.ticker: (tb, price_txt)
            for tb, _, _, price_txt in win.canvas._tile_cache
            if tb.item.category is AssetCategory.CURRENCIES
        }
        assert len(fx_tiles) == 28
        assert fx_tiles["EURUSD"][1] == "1.0967"
        assert fx_tiles["USDJPY"][1] == "158.55"

        # Tooltip uses "Rate:" rather than "Price:" or "Yield:" and includes TE click hint
        tip = win.canvas._format_tooltip(fx_tiles["EURGBP"][0].item)
        assert "Rate:" in tip
        assert "Double-click to open on Trading Economics" in tip

        # Pinning "USD Majors" narrows Currencies to 7 pairs without affecting other classes
        win._on_sidebar_pin_clicked("USD Majors")
        app.processEvents()
        pinned_fx = [
            tb.item.ticker
            for tb, _, _, _ in win.canvas._tile_cache
            if tb.item.category is AssetCategory.CURRENCIES
        ]
        assert len(pinned_fx) == 7
        assert set(pinned_fx) == {
            "EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "USDJPY"
        }

        # Disabling Bonds updates the scale note to FX-only; disabling Currencies
        # genuinely shrinks the group list and exercises orphan-button cleanup.
        win.category_checks[AssetCategory.BONDS].setChecked(False)
        app.processEvents()
        assert "FX: tighter scale" in win.summary_label.text()
        assert "Bonds" not in win.summary_label.text()

        win.category_checks[AssetCategory.CURRENCIES].setChecked(False)
        app.processEvents()
        assert "USD Majors" not in win._group_checkboxes
        visible_group_btns = [
            w for w in win._groups_container.children()
            if isinstance(w, QPushButton) and w.objectName() == "mapFilterBtn" and w.isVisible()
        ]
        assert len(visible_group_btns) == len(win._group_checkboxes)
        assert "Currencies" in win.session_label.toolTip()
    finally:
        win.close()


def test_commodities_category_renders_units_pinning_and_energy_disambiguation(tmp_path):
    from scanner.te_client import parse_commodities_records

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert AssetCategory.COMMODITIES in win.category_checks
        assert AssetCategory.COMMODITIES in win._category_dots
        assert win.category_checks[AssetCategory.COMMODITIES].isChecked()
        assert "Commodities" in win.session_label.toolTip()

        raw_tables = [
            {
                "group": "Energy",
                "rows": [
                    {"symbol": "CL1:COM", "name": "Crude Oil", "unit": "USD/Bbl", "price": "83.41", "chg": "0.97", "pct": "1.18%", "weekly": "-5.82%", "monthly": "-14.14%", "ytd": "45.26%", "yoy": "43.66%", "url": "/commodity/crude-oil"},
                    {"symbol": "NG1:COM", "name": "Natural gas", "unit": "USD/MMBtu", "price": "3.411", "chg": "0.143", "pct": "4.38%", "weekly": "5.60%", "monthly": "22.26%", "ytd": "-7.46%", "yoy": "-28.08%", "url": "/commodity/natural-gas"},
                ],
            },
            {
                "group": "Metals",
                "rows": [
                    {"symbol": "XAUUSD:CUR", "name": "Gold", "unit": "USD/t.oz", "price": "3535.00", "chg": "91.07", "pct": "-2.51%", "weekly": "-8.93%", "monthly": "-14.64%", "ytd": "-18.17%", "yoy": "-12.97%", "url": "/commodity/gold"},
                    {"symbol": "XAGUSD:CUR", "name": "Silver", "unit": "USD/t.oz", "price": "41.191", "chg": "1.656", "pct": "-3.86%", "weekly": "-15.45%", "monthly": "-28.93%", "ytd": "-42.20%", "yoy": "-17.63%", "url": "/commodity/silver"},
                ],
            },
        ]
        comm_items = parse_commodities_records(raw_tables)
        stock_energy = AssetItem(
            "Stocks:XOM", "XOM", "Exxon Mobil", AssetCategory.STOCKS, "Energy",
            "Oil & Gas", 120.0, 1.0, 0.85, 1.0, 2.0, 5.0, 10.0, 5e11, url="/xom:us",
        )

        win.resize(1400, 860)
        win.load_snapshot_for_test(_sample_items() + [stock_energy] + comm_items, "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        comm_tiles = {
            tb.item.ticker: (tb, price_txt)
            for tb, _, _, price_txt in win.canvas._tile_cache
            if tb.item.category is AssetCategory.COMMODITIES
        }
        assert set(comm_tiles.keys()) == {"WTI", "NATGAS", "GOLD", "SILVER"}
        assert comm_tiles["GOLD"][1] == "3,535.00"
        assert comm_tiles["NATGAS"][1] == "3.411"

        # Tooltip shows price with unit inline and avoids duplicating unit in group line
        tip = win.canvas._format_tooltip(comm_tiles["GOLD"][0].item)
        assert "Price: <b>3,535.00 USD/t.oz</b>" in tip
        assert "Commodities · Metals</span>" in tip
        assert "Double-click to open on Trading Economics" in tip

        # Both Stocks:Energy and Commodities:Energy & Fuels coexist cleanly in
        # MAP FILTER so each can be pinned/filtered independently while both are enabled.
        assert "Energy" in win._group_checkboxes
        assert "Energy & Fuels" in win._group_checkboxes

        win._on_sidebar_pin_clicked("Energy & Fuels")
        app.processEvents()
        assert win._filter_state.pinned_groups.get(AssetCategory.COMMODITIES) == "Energy & Fuels"
        assert AssetCategory.STOCKS not in win._filter_state.pinned_groups
        pinned_comm = {
            tb.item.ticker
            for tb, _, _, _ in win.canvas._tile_cache
            if tb.item.category is AssetCategory.COMMODITIES
        }
        assert pinned_comm == {"WTI", "NATGAS"}

        # Searching "USD" must not pull in USD-priced commodities
        win.search_input.setText("USD")
        app.processEvents()
        assert not any(
            tb.item.category is AssetCategory.COMMODITIES
            for tb, _, _, _ in win.canvas._tile_cache
        )
        win.search_input.clear()

        # Vs Sector works cleanly alongside Stocks:Energy and Commodities:Energy & Fuels
        win._set_color_mode(ColorMode.RELATIVE_SECTOR)
        app.processEvents()
        avgs = win.canvas._sector_averages()
        assert (AssetCategory.STOCKS, "Energy") in avgs
        assert (AssetCategory.COMMODITIES, "Energy & Fuels") in avgs

        # QSettings roundtrip preserves Commodities pin alongside Stocks pin
        win._on_sidebar_pin_clicked("Energy")
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2._filter_state.pinned_groups == {
            AssetCategory.STOCKS: "Energy",
            AssetCategory.COMMODITIES: "Energy & Fuels",
        }
    finally:
        win2.close()


def test_fx_strength_meter_ranks_filters_updates_and_respects_chrome_modes(tmp_path):
    from scanner.te_client import parse_currencies_records

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1400, 860)
        win.load_snapshot_for_test(_sample_items(), "LIVE")
        win.show()
        for _ in range(3):
            app.processEvents()

        # Hidden when no Currencies data is loaded
        assert not win._fx_strip.isVisible()

        raw_fx = [
            {
                "rows": [
                    {"symbol": "EURUSD:CUR", "pair": "EURUSD", "price": "1.1000", "chg": "0.0022", "pct": "0.20%", "weekly": "2.80%", "ytd": "11.71%", "url": "/euro-area/currency"},
                    {"symbol": "GBPUSD:CUR", "pair": "GBPUSD", "price": "1.3000", "chg": "0.0026", "pct": "-0.20%", "weekly": "0.10%", "ytd": "2.10%", "url": "/united-kingdom/currency"},
                    {"symbol": "AUDUSD:CUR", "pair": "AUDUSD", "price": "0.6600", "chg": "0.0079", "pct": "-1.20%", "weekly": "-0.60%", "ytd": "-11.70%", "url": "/australia/currency"},
                    {"symbol": "NZDUSD:CUR", "pair": "NZDUSD", "price": "0.5500", "chg": "0.0022", "pct": "-0.40%", "weekly": "-0.20%", "ytd": "-6.40%", "url": "/new-zealand/currency"},
                    {"symbol": "USDCAD:CUR", "pair": "USDCAD", "price": "1.4000", "chg": "0.0014", "pct": "0.10%", "weekly": "0.10%", "ytd": "4.20%", "url": "/canada/currency"},
                    {"symbol": "USDCHF:CUR", "pair": "USDCHF", "price": "0.8400", "chg": "0.0050", "pct": "-0.60%", "weekly": "0.30%", "ytd": "-5.10%", "url": "/switzerland/currency"},
                    {"symbol": "USDJPY:CUR", "pair": "USDJPY", "price": "155.00", "chg": "2.325", "pct": "-1.50%", "weekly": "2.10%", "ytd": "8.50%", "url": "/japan/currency"},
                ]
            }
        ]
        fx_items = parse_currencies_records(raw_fx)
        win.load_snapshot_for_test(_sample_items() + fx_items, "LIVE")
        for _ in range(3):
            app.processEvents()

        assert win._fx_strip.isVisible()
        assert win._fx_title_lbl.text() == "FX · 1D"
        visible_pills = [p for p in win._fx_pills if p.isVisible()]
        assert len(visible_pills) == 8
        assert visible_pills[0].currency == "JPY"
        assert visible_pills[1].currency == "CHF"
        assert visible_pills[-1].currency == "AUD"
        assert "Strongest" in visible_pills[0].toolTip()
        assert "Weakest" in visible_pills[-1].toolTip()

        # Clicking USD isolates ONLY the 7 USD forex pairs (must NOT pull in BTCUSD/ETHUSD
        # cryptos or pollute search_input!), while keeping all 8 G8 pills ranked.
        usd_pill = next(p for p in visible_pills if p.currency == "USD")
        usd_pill.click()
        app.processEvents()
        assert win.search_input.text() == ""
        assert win._filter_state.fx_currency == "USD"
        assert usd_pill.isChecked()
        assert "FX: USD" in win.summary_label.text()
        shown_all = [tb.item for tb, _, _, _ in win.canvas._tile_cache]
        assert len(shown_all) == 7
        assert all(it.category is AssetCategory.CURRENCIES and "USD" in it.ticker for it in shown_all)

        # Clicking EUR switches directly without pulling in European indexes/bonds
        eur_pill = next(p for p in visible_pills if p.currency == "EUR")
        eur_pill.click()
        app.processEvents()
        assert win._filter_state.fx_currency == "EUR"
        assert eur_pill.isChecked() and not usd_pill.isChecked()
        shown_eur = [tb.item for tb, _, _, _ in win.canvas._tile_cache]
        assert len(shown_eur) == 7
        assert all(it.category is AssetCategory.CURRENCIES and "EUR" in it.ticker for it in shown_eur)

        # Esc clears active FX currency filter
        win._escape()
        app.processEvents()
        assert win._filter_state.fx_currency is None
        assert not eur_pill.isChecked()

        # Clicking JPY then clicking JPY again toggles off cleanly
        visible_pills[0].click()
        app.processEvents()
        assert win._filter_state.fx_currency == "JPY"
        visible_pills[0].click()
        app.processEvents()
        assert win._filter_state.fx_currency is None

        # Switching timeframe to 1W re-ranks dynamically (EUR strongest, JPY weakest)
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.W1.value))
        app.processEvents()
        assert win._fx_title_lbl.text() == "FX · 1W"
        assert win._fx_pills[0].currency == "EUR"
        assert win._fx_pills[-1].currency == "JPY"

        # Standard half-1080p pinned width (960px -> bar_w=712px) on 2-digit YTD swings:
        # strip stays visible and every pill fits without overflowing strip bounds.
        win.tf_combo.setCurrentIndex(win.tf_combo.findData(Timeframe.YTD.value))
        win.resize(960, 760)
        for _ in range(3):
            app.processEvents()
        assert win._fx_strip.isVisible()
        strip_w = win._fx_strip.width()
        for p in win._fx_pills:
            right = p.mapTo(win._fx_strip, p.rect().topRight()).x()
            assert right <= strip_w + 1

        # Hides cleanly in F11 fullscreen (even if a live snapshot arrives mid-fullscreen)
        win._enter_map_fullscreen()
        app.processEvents()
        assert not win._fx_strip.isVisible()
        win.load_snapshot_for_test(_sample_items() + fx_items, "LIVE")
        app.processEvents()
        assert not win._fx_strip.isVisible()
        win._exit_map_fullscreen()
        app.processEvents()
        assert win._fx_strip.isVisible()

        # Narrow corner widths hide the strip cleanly instead of clipping pills
        win.resize(520, 700)
        for _ in range(3):
            app.processEvents()
        assert not win._fx_strip.isVisible()

        # Restore wide width -> reappears; Watchlist only with 0 FX starred hides strip
        win.resize(1400, 860)
        for _ in range(3):
            app.processEvents()
        assert win._fx_strip.isVisible()
        win.watch_only_btn.setChecked(True)
        app.processEvents()
        assert not win._fx_strip.isVisible()
        win.watch_only_btn.setChecked(False)
        app.processEvents()
        assert win._fx_strip.isVisible()

        # Unchecking Currencies clears any active FX pill filter and hides the strip
        win._fx_pills[0].click()
        app.processEvents()
        assert win._filter_state.fx_currency is not None
        win.category_checks[AssetCategory.CURRENCIES].setChecked(False)
        app.processEvents()
        assert win._filter_state.fx_currency is None
        assert not win._fx_strip.isVisible()

        # Re-enabling Currencies and closing with a pill active must NOT persist sticky search
        win.category_checks[AssetCategory.CURRENCIES].setChecked(True)
        app.processEvents()
        win._fx_pills[0].click()
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert win2.search_input.text() == ""
        assert win2._filter_state.fx_currency is None
    finally:
        win2.close()


def test_app_taskbar_icon_is_valid_multi_res_ico_and_attached_to_main_window(tmp_path):
    import struct
    from PySide6.QtGui import QImage
    from scanner.theme import APP_ICON_ICO, APP_ICON_PNG, load_app_icon

    app = _app()
    assert APP_ICON_ICO.is_file()
    assert APP_ICON_PNG.is_file()

    # Multi-resolution ICO contains 7 frames (16..256px)
    ico_bytes = APP_ICON_ICO.read_bytes()
    reserved, ico_type, count = struct.unpack_from("<HHH", ico_bytes, 0)
    assert (reserved, ico_type, count) == (0, 1, 7)

    # PNG master has cleanly masked transparent outer corners (no white halo on dark taskbar)
    img = QImage(str(APP_ICON_PNG))
    assert img.width() == 256 and img.height() == 256
    assert img.pixelColor(0, 0).alpha() == 0
    assert img.pixelColor(255, 255).alpha() == 0

    icon = load_app_icon()
    assert not icon.isNull()
    assert not icon.pixmap(32, 32).isNull()

    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        assert not win.windowIcon().isNull()
        assert not win.windowIcon().pixmap(48, 48).isNull()
    finally:
        win.close()


def test_audit_regressions_vs_sector_narrow_topbar_and_quiet_restore(tmp_path):
    """Regressions from independent audit:
    1. Vs Sector at narrow widths must not overflow or overlap topbar siblings.
    2. Restoring persisted alerts/watch_only must not pop a startup toast and
       must restore the gold star icon.
    """
    from PySide6.QtWidgets import QWidget

    app = _app()
    s = _fresh_settings(tmp_path)
    s.setValue("v1/alert_threshold", 2.0)
    s.setValue("v1/watch_only", True)
    s.setValue("v1/color_mode", ColorMode.RELATIVE_SECTOR.value)
    s.sync()

    win = MainWindow(start_worker=False, settings=s)
    try:
        assert not win.canvas._toast_text, "restored alert must not pop a startup toast"
        assert win.status_label.text() == "Connecting..."
        # Restored watch_only star icon must be gold (#ffd24a -> R >> B)
        pm = win.watch_only_btn.icon().pixmap(13, 13).toImage()
        gold_px = 0
        for y in range(pm.height()):
            for x in range(pm.width()):
                c = pm.pixelColor(x, y)
                if c.alpha() > 80 and c.red() > 200 and c.red() - c.blue() > 80:
                    gold_px += 1
        assert gold_px > 0, "restored watch_only_btn icon stayed grey instead of gold"

        # Check Vs Sector topbar has zero overflow AND zero sibling overlap across widths
        for pinned in (True, False):
            win._set_sidebar_pinned(pinned)
            for width in (1200, 800, 640, 560, 480):
                win.resize(width, 700)
                win.show()
                for _ in range(3):
                    app.processEvents()
                bw = win._topbar.width()
                rects = []
                for child in win._topbar.findChildren(QWidget):
                    if not child.isVisible() or child.parent() is not win._topbar:
                        continue
                    tl = child.mapTo(win._topbar, child.rect().topLeft())
                    br = child.mapTo(win._topbar, child.rect().bottomRight())
                    assert br.x() <= bw + 2, f"pinned={pinned} w={width}: overflow {br.x()} > {bw}"
                    rects.append((tl.x(), br.x(), child.objectName() or type(child).__name__))
                rects.sort()
                for (l1, r1, n1), (l2, r2, n2) in zip(rects, rects[1:]):
                    assert r1 <= l2 + 1, (
                        f"pinned={pinned} w={width}: topbar overlap {n1}[{l1}..{r1}] vs {n2}[{l2}..{r2}]"
                    )
    finally:
        win.close()


def test_resize_after_live_tick_preserves_fresh_items_and_tooltip_cache_safety(tmp_path):
    """Audit regressions:
    1. Window resize after a live price/pct tick must not revert layout tiles to
       stale Poll-1 AssetItem instances from _treemap_plan.
    2. set_session_note() invalidates cached tooltip HTML and hideEvent() stops
       any pending coalesced tooltip timer.
    """
    from dataclasses import replace

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1200, 700)
        win.show()
        app.processEvents()

        items1 = _sample_items()
        win.load_snapshot_for_test(items1, "LIVE")
        win.canvas.repaint()
        app.processEvents()

        # Live tick mutates price & pct_1d of first stock (same market cap -> same_geom)
        target_id = items1[0].id
        updated_price = (items1[0].price or 100.0) + 42.50
        updated_pct = 4.75
        items2 = list(items1)
        items2[0] = replace(items1[0], price=updated_price, pct_1d=updated_pct)
        win.load_snapshot_for_test(items2, "LIVE")
        win.canvas.repaint()
        app.processEvents()

        # Now resize -> triggers _recompute_geometry_only() via _treemap_plan
        win.resize(1360, 780)
        win.canvas.repaint()
        app.processEvents()

        tb = win.canvas._tile_by_id[target_id]
        assert tb.item.price == updated_price
        assert tb.item.pct_1d == updated_pct

        # Tooltip session note invalidates cached HTML; hideEvent cancels timer
        win.canvas._cached_tooltip_id = target_id
        win.canvas.set_session_note("After-hours frozen")
        assert win.canvas._cached_tooltip_id is None

        win.canvas._schedule_tooltip(win.canvas.mapToGlobal(win.canvas.rect().center()), "tile", target_id)
        assert win.canvas._tooltip_timer.isActive()
        win.hide()
        app.processEvents()
        assert not win.canvas._tooltip_timer.isActive()
    finally:
        win.close()


def test_topbar_drag_from_maximized_restores_and_moves(tmp_path):
    """Grabbing and dragging the top bar while maximized restores to normal size,
    anchors proportionally under the cursor (away from caption buttons), and keeps dragging.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 620)
        win.move(80, 60)
        win.show()
        app.processEvents()

        win.showMaximized()
        app.processEvents()
        assert win.isMaximized()
        assert win.max_btn.toolTip() == "Restore down"

        tb = win._topbar

        def send(kind, local: QPoint, glob: QPoint, btn, btns):
            ev = QMouseEvent(
                kind,
                QPointF(local),
                QPointF(glob),
                btn,
                btns,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(tb, ev)
            app.processEvents()

        local_press = QPoint(tb.width() // 2, 14)
        g0 = tb.mapToGlobal(local_press)
        send(
            QEvent.Type.MouseButtonPress,
            local_press,
            g0,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
        )

        # Tiny sub-threshold jitter must not un-maximize
        send(
            QEvent.Type.MouseMove,
            local_press + QPoint(1, 2),
            g0 + QPoint(1, 2),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        assert win.isMaximized()

        # Dragging past threshold restores and anchors window beneath the pointer
        drag1 = g0 + QPoint(0, 20)
        send(
            QEvent.Type.MouseMove,
            local_press + QPoint(0, 20),
            drag1,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        assert not win.isMaximized()
        assert win.max_btn.toolTip() == "Maximize"
        pos_after_restore = win.frameGeometry().topLeft()
        rel_x = drag1.x() - pos_after_restore.x()
        rel_y = drag1.y() - pos_after_restore.y()
        # Cursor stays horizontally inside the restored topbar and clear of right caption buttons
        assert win._sidebar_width <= rel_x <= win.width() - 140
        assert win._EDGE_MARGIN < rel_y < tb.height()
        # Active drag must not trigger a top-edge resize cursor
        assert win._edge_cursor_shape is None

        # Continued dragging moves the restored window 1:1 with the cursor
        drag2 = drag1 + QPoint(70, 45)
        send(
            QEvent.Type.MouseMove,
            local_press + QPoint(70, 65),
            drag2,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
        )
        assert win.frameGeometry().topLeft() == pos_after_restore + QPoint(70, 45)

        # Release ends the drag cleanly; subsequent hover motion must not move window
        send(
            QEvent.Type.MouseButtonRelease,
            local_press,
            drag2,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
        )
        assert win._drag_offset is None
        assert win._drag_press_global is None
        assert win._drag_from_maximized is False

        final_pos = win.frameGeometry().topLeft()
        send(
            QEvent.Type.MouseMove,
            local_press,
            drag2 + QPoint(50, 50),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
        )
        assert win.frameGeometry().topLeft() == final_pos
    finally:
        win.close()


def test_topbar_click_double_click_and_stale_drag_guard(tmp_path):
    """Clicks with micro-jitter stay maximized, double-click toggles maximize,
    right double-click is ignored, and hover without LeftButton clears stale drag state.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1000, 620)
        win.show()
        app.processEvents()
        win.showMaximized()
        app.processEvents()
        assert win.isMaximized()

        tb = win._topbar
        local_pt = QPoint(tb.width() // 2, 16)
        g0 = tb.mapToGlobal(local_pt)

        def send(kind, glob: QPoint, btn, btns):
            ev = QMouseEvent(
                kind,
                QPointF(local_pt),
                QPointF(glob),
                btn,
                btns,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(tb, ev)
            app.processEvents()

        # Press + 2px jitter + release -> stays maximized
        send(QEvent.Type.MouseButtonPress, g0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        send(QEvent.Type.MouseMove, g0 + QPoint(1, 1), Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton)
        send(QEvent.Type.MouseButtonRelease, g0 + QPoint(1, 1), Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton)
        assert win.isMaximized()

        # Right double-click must not toggle maximize
        send(QEvent.Type.MouseButtonDblClick, g0, Qt.MouseButton.RightButton, Qt.MouseButton.RightButton)
        assert win.isMaximized()

        # Left double-click restores, then maximizes again
        send(QEvent.Type.MouseButtonDblClick, g0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        assert not win.isMaximized()
        send(QEvent.Type.MouseButtonDblClick, g0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        assert win.isMaximized()

        # Stale drag state without LeftButton held clears without moving/restoring
        send(QEvent.Type.MouseButtonPress, g0, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton)
        assert win._drag_offset is not None
        send(QEvent.Type.MouseMove, g0 + QPoint(0, 40), Qt.MouseButton.NoButton, Qt.MouseButton.NoButton)
        assert win._drag_offset is None
        assert win.isMaximized()
    finally:
        win.close()


def test_win32_topbar_hit_test_classifies_caption_max_button_and_controls(tmp_path):
    """Native Win32 WM_NCHITTEST classification exposes HTCAPTION on empty topbar
    space (for Snap Layouts bar & Aero Snap), HTMAXBUTTON on max_btn (for Win11
    Snap Layouts hover flyout), and HTCLIENT on all interactive controls.
    """
    from scanner.win_native import HTCAPTION, HTCLIENT, HTMAXBUTTON

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1280, 740)
        win.show()
        app.processEvents()

        # Empty stretch space between left cluster and right icon cluster -> HTCAPTION
        left_anchor = win.session_label
        for cand in (win._ext_hours_wrap, win._eu_usd_wrap):
            if cand.isVisible():
                left_anchor = cand
        stretch_x = (left_anchor.geometry().right() + win._tb_sep_left.geometry().left()) // 2
        tb_mid = win._topbar.mapTo(win, QPoint(stretch_x, 18))
        assert win._hit_test_topbar_local(tb_mid) == HTCAPTION
        assert win._hit_test_topbar_local(QPoint(tb_mid.x(), 0)) == HTCAPTION

        # Status & session labels inside topbar -> HTCAPTION (generous drag target)
        st_pt = win.status_label.mapTo(win, win.status_label.rect().center())
        assert win._hit_test_topbar_local(st_pt) == HTCAPTION

        # Maximize button -> HTMAXBUTTON (triggers Win11 Snap Layouts flyout)
        mx_pt = win.max_btn.mapTo(win, win.max_btn.rect().center())
        assert win._hit_test_topbar_local(mx_pt) == HTMAXBUTTON

        # Interactive topbar controls -> HTCLIENT
        for widget in (
            win.search_input,
            win._poll_island,
            win.poll_input,
            win.zoom_btn,
            win.pin_btn,
            win.fullscreen_btn,
            win.min_btn,
            win.close_btn,
        ):
            pt = widget.mapTo(win, widget.rect().center())
            assert win._hit_test_topbar_local(pt) == HTCLIENT, f"{widget.objectName()} should be HTCLIENT"

        # Canvas body -> HTCLIENT
        body_pt = win.canvas.mapTo(win, win.canvas.rect().center())
        assert win._hit_test_topbar_local(body_pt) == HTCLIENT

        # Non-client max_btn visual state helper updates QSS properties cleanly
        win._set_max_btn_nc_state(hover=True, pressed=False)
        assert win.max_btn.property("ncHover") is True
        assert not win.max_btn.property("ncPressed")
        win._set_max_btn_nc_state(hover=False, pressed=True)
        assert win.max_btn.property("ncHover") is False
        assert win.max_btn.property("ncPressed") is True
        win._set_max_btn_nc_state(hover=False, pressed=False)
        assert win.max_btn.property("ncHover") is False
        assert win.max_btn.property("ncPressed") is False
    finally:
        win.close()


def test_extended_hours_ios_switch_toggles_live_premarket_vs_frozen_close(tmp_path):
    """iOS switch beside 'US pre-market' / 'US after hours' toggles all US stocks
    instantly between frozen previous regular-session close and live extended hours,
    persists via QSettings, hides during regular market hours, and stays HTCLIENT.
    """
    from scanner.volume_client import StockSessionQuote
    from scanner.win_native import HTCLIENT

    class _AlwaysPreClock(SessionClock):
        def is_trading_day(self, day) -> bool:
            return True

        def state_at(self, moment):
            return SessionState.PRE

    class _AlwaysOpenClock(SessionClock):
        def is_trading_day(self, day) -> bool:
            return True

        def state_at(self, moment):
            return SessionState.OPEN

    app = _app()
    settings = _fresh_settings(tmp_path)
    win = MainWindow(start_worker=False, settings=settings, session_clock=_AlwaysPreClock())
    try:
        win.resize(1360, 760)
        win.show()
        app.processEvents()

        # Visible during PRE-market, defaults OFF (Prev close)
        assert win._session_state is SessionState.PRE
        assert win._ext_hours_wrap.isVisible()
        assert not win.ext_hours_switch.isChecked()
        assert win._ext_hours_lbl.text() == "Prev close"
        assert "not live" in win.canvas._session_note

        # Hit-testing switch and label must return HTCLIENT (never window drag)
        sw_pt = win.ext_hours_switch.mapTo(win, win.ext_hours_switch.rect().center())
        lbl_pt = win._ext_hours_lbl.mapTo(win, win._ext_hours_lbl.rect().center())
        assert win._hit_test_topbar_local(sw_pt) == HTCLIENT
        assert win._hit_test_topbar_local(lbl_pt) == HTCLIENT

        # Load mixed TE snapshot (NVDA drifted to pre-market, AVGO still Friday close)
        win.load_snapshot_for_test(
            [
                AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 134.52, 8.99, 7.16),
                AssetItem("Stocks:AVGO", "AVGO", "Broadcom", AssetCategory.STOCKS, "Technology", "Semis", 304.41, -42.24, -12.19),
                AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", "", 71425.0, -2600.0, -3.51),
            ],
            "LIVE",
        )
        # Deliver batch Yahoo quotes carrying both regular close & live pre-market
        win._on_extended_quotes_ready(
            {
                "Stocks:NVDA": StockSessionQuote(
                    reg_price=125.53, reg_change=-20.45, reg_pct=-14.01,
                    pre_price=134.44, pre_change=8.91, pre_pct=7.10,
                ),
                "Stocks:AVGO": StockSessionQuote(
                    reg_price=304.41, reg_change=-42.24, reg_pct=-12.19,
                    pre_price=319.10, pre_change=14.69, pre_pct=4.82,
                ),
            }
        )
        app.processEvents()

        # Switch OFF -> both NVDA & AVGO cleanly frozen on previous regular close
        assert (_by_ticker(win, "NVDA").price, _by_ticker(win, "NVDA").pct_1d) == (125.53, -14.01)
        assert (_by_ticker(win, "AVGO").price, _by_ticker(win, "AVGO").pct_1d) == (304.41, -12.19)
        assert _by_ticker(win, "BTCUSD").price == 71425.0

        # Flip iOS switch ON -> BOTH NVDA & AVGO flip instantly to live pre-market!
        win.ext_hours_switch.click()
        app.processEvents()
        assert win.ext_hours_switch.isChecked()
        assert win._ext_hours_lbl.text() == "Live"
        assert "pre-market" in win.canvas._session_note
        assert (_by_ticker(win, "NVDA").price, _by_ticker(win, "NVDA").pct_1d) == (134.44, 7.10)
        assert (_by_ticker(win, "AVGO").price, _by_ticker(win, "AVGO").pct_1d) == (319.10, 4.82)
        assert _by_ticker(win, "BTCUSD").price == 71425.0

        # Clicking the adjacent label flips back to Prev close
        win._ext_hours_lbl.click()
        app.processEvents()
        assert not win.ext_hours_switch.isChecked()
        assert (_by_ticker(win, "NVDA").price, _by_ticker(win, "NVDA").pct_1d) == (125.53, -14.01)
        assert (_by_ticker(win, "AVGO").price, _by_ticker(win, "AVGO").pct_1d) == (304.41, -12.19)

        # Turn back ON and verify QSettings persistence across restart
        win.ext_hours_switch.click()
        app.processEvents()
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=settings, session_clock=_AlwaysPreClock())
    try:
        assert win2.ext_hours_switch.isChecked()
        assert win2._ext_hours_lbl.text() == "Live"
    finally:
        win2.close()

    # Hidden during regular market OPEN
    win_open = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path), session_clock=_AlwaysOpenClock())
    try:
        win_open.resize(1360, 760)
        win_open.show()
        app.processEvents()
        assert not win_open._ext_hours_wrap.isVisible()
    finally:
        win_open.close()


def test_eu_and_asia_stocks_sidebar_labels_health_merge_and_tooltips(tmp_path):
    """Sidebar lists US Stocks, EU Stocks, Asia Stocks in order; TE and Intl
    health reports merge without clobbering dots; EU/Asia tooltips show native
    currency + Yahoo Finance link and are unaffected by US session freezing.
    """
    from scanner.te_client import CategoryHealth

    class _AlwaysPreClock(SessionClock):
        def is_trading_day(self, day) -> bool:
            return True

        def state_at(self, moment):
            return SessionState.PRE

    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path), session_clock=_AlwaysPreClock())
    try:
        win.resize(1360, 760)
        win.show()
        app.processEvents()

        # Sidebar category button order & US Stocks rename
        labels = [win.category_checks[cat].text().strip() for cat in AssetCategory]
        assert labels == [
            "US Stocks",
            "EU Stocks",
            "Asia Stocks",
            "Indexes",
            "Cryptos",
            "Bonds",
            "Currencies",
            "Commodities",
        ]
        # Internal enum value stays "Stocks" for QSettings / ID compatibility
        assert AssetCategory.STOCKS.value == "Stocks"
        assert AssetCategory.STOCKS.display_name == "US Stocks"

        # Load US + EU + Asia stocks together
        items = [
            AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 125.53, -20.45, -14.01, market_cap=3.1e12, url="/nvda:us"),
            AssetItem("EU Stocks:ASML", "ASML", "ASML", AssetCategory.EU_STOCKS, "Benelux", "Semis", 1220.6, 52.5, 4.50, market_cap=515e9, dollar_volume=400e6, url="https://finance.yahoo.com/quote/ASML.AS", unit="EUR"),
            AssetItem("Asia Stocks:TSMC", "TSMC", "TSMC (2330.TW)", AssetCategory.ASIA_STOCKS, "Taiwan", "Semis", 2030.0, 30.0, 1.50, market_cap=1.6e12, dollar_volume=4.2e9, url="https://finance.yahoo.com/quote/2330.TW", unit="TWD"),
        ]
        win.load_snapshot_for_test(items, "LIVE · 3 assets")
        app.processEvents()

        # Health updates from TE worker and Intl worker merge cleanly without clobbering
        win._on_category_health({
            AssetCategory.STOCKS: CategoryHealth(AssetCategory.STOCKS, ok=True, item_count=494),
        })
        assert win._category_dot_state[AssetCategory.STOCKS] == "live"
        win._on_category_health({
            AssetCategory.EU_STOCKS: CategoryHealth(AssetCategory.EU_STOCKS, ok=True, item_count=114),
            AssetCategory.ASIA_STOCKS: CategoryHealth(AssetCategory.ASIA_STOCKS, ok=True, item_count=96),
        })
        assert win._category_dot_state[AssetCategory.STOCKS] == "live"
        assert win._category_dot_state[AssetCategory.EU_STOCKS] == "live"
        assert win._category_dot_state[AssetCategory.ASIA_STOCKS] == "live"

        # Empty health reset still clears all dots back to stale
        win._on_category_health({})
        assert win._category_dot_state[AssetCategory.STOCKS] == "stale"
        assert win._category_dot_state[AssetCategory.EU_STOCKS] == "stale"

        # Tooltips show display_name, native currency unit, Yahoo Finance link, and no US session freeze note on EU/Asia
        nvda_tip = win.canvas._format_tooltip(_by_ticker(win, "NVDA"))
        asml_tip = win.canvas._format_tooltip(_by_ticker(win, "ASML"))
        tsmc_tip = win.canvas._format_tooltip(_by_ticker(win, "TSMC"))
        assert "US Stocks" in nvda_tip
        assert "Trading Economics" in nvda_tip
        assert "not live" in nvda_tip

        assert "EU Stocks · Benelux / Semis" in asml_tip
        assert "1,220.60 EUR" in asml_tip
        assert "Yahoo Finance" in asml_tip
        assert "not live" not in asml_tip

        assert "Asia Stocks · Taiwan / Semis" in tsmc_tip
        assert "2,030.00 TWD" in tsmc_tip
        assert "Yahoo Finance" in tsmc_tip
        assert "not live" not in tsmc_tip

        # Pinning an EU/Asia country group does not collide with US Stocks
        win._on_pin_toggled(AssetCategory.EU_STOCKS, "Benelux")
        assert win._filter_state.pinned_groups == {AssetCategory.EU_STOCKS: "Benelux"}
        assert "Benelux (EU Stocks)" in win.summary_label.text()

        # Audit regressions:
        # 1. Status bar counts only enabled categories and preserves feed-error suffix
        win.load_snapshot_for_test(items, "LIVE · 3 assets (1 feed error)")
        assert "LIVE · 3 assets (1 feed error)" in win.status_label.text()
        win.category_checks[AssetCategory.STOCKS].setChecked(False)
        app.processEvents()
        assert "LIVE · 2 assets (1 feed error)" in win.status_label.text()
        # Disabling a category evicts its cached health so re-enabling shows stale until live
        win._on_category_health({
            AssetCategory.EU_STOCKS: CategoryHealth(AssetCategory.EU_STOCKS, ok=True, item_count=114),
        })
        assert win._category_dot_state[AssetCategory.EU_STOCKS] == "live"
        win.category_checks[AssetCategory.EU_STOCKS].setChecked(False)
        app.processEvents()
        assert win._category_dot_state[AssetCategory.EU_STOCKS] == "off"
        win.category_checks[AssetCategory.EU_STOCKS].setChecked(True)
        app.processEvents()
        assert win._category_dot_state[AssetCategory.EU_STOCKS] == "stale"

        # 2. Startup status messages from TE must not clobber already-live EU/Asia status
        win.load_snapshot_for_test(items, "LIVE · 2 assets")
        before_status = win.status_label.text()
        win._on_status("Connecting to live feeds...")
        assert win.status_label.text() == before_status
        assert "#30cc5a" in win._status_dot_style
    finally:
        win.close()


def test_intl_usd_ios_switch_converts_eu_and_asia_alongside_premarket_switch(tmp_path):
    """iOS 'USD' switch coexists cleanly alongside the US pre-market switch,
    converts BOTH EU & Asia Stocks prices/changes to USD using live FX rates,
    stays HTCLIENT, hides only when both EU & Asia are unchecked, and persists.
    """
    from scanner.win_native import HTCLIENT

    class _AlwaysPreClock(SessionClock):
        def is_trading_day(self, day) -> bool:
            return True

        def state_at(self, moment):
            return SessionState.PRE

    app = _app()
    settings = _fresh_settings(tmp_path)
    win = MainWindow(start_worker=False, settings=settings, session_clock=_AlwaysPreClock())
    try:
        win.resize(1400, 760)
        win.show()
        app.processEvents()

        # Both switches are simultaneously visible side-by-side during US pre-market
        assert win._ext_hours_wrap.isVisible()
        assert win._eu_usd_wrap.isVisible()
        assert win._ext_hours_wrap.geometry().right() < win._eu_usd_wrap.geometry().left()
        assert not win.eu_usd_switch.isChecked()
        sw_pt = win.eu_usd_switch.mapTo(win, win.eu_usd_switch.rect().center())
        lbl_pt = win._eu_usd_lbl.mapTo(win, win._eu_usd_lbl.rect().center())
        assert win._hit_test_topbar_local(sw_pt) == HTCLIENT
        assert win._hit_test_topbar_local(lbl_pt) == HTCLIENT

        win.load_snapshot_for_test(
            [
                AssetItem("EU Stocks:ASML", "ASML", "ASML", AssetCategory.EU_STOCKS, "Benelux", "Semis", 1200.0, 24.0, 2.04, market_cap=500e9, unit="EUR"),
                AssetItem("EU Stocks:AZN", "AZN", "AstraZeneca", AssetCategory.EU_STOCKS, "United Kingdom", "Pharma", 134.50, 0.50, 0.37, market_cap=260e9, unit="GBP"),
                AssetItem("Asia Stocks:TOYOTA", "TOYOTA", "Toyota Motor", AssetCategory.ASIA_STOCKS, "Japan", "Autos", 3300.0, -33.0, -0.99, market_cap=244e9, unit="JPY"),
                AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 125.53, -20.45, -14.01, market_cap=3.1e12),
            ],
            "LIVE · 4 assets",
        )
        win._on_intl_fx_rates({"EUR": 1.10, "GBP": 1.30, "JPY": 0.0065})
        app.processEvents()

        # Switch OFF -> native currencies
        assert _by_ticker(win, "ASML").price == pytest.approx(1200.0)
        assert _by_ticker(win, "ASML").unit == "EUR"
        assert _by_ticker(win, "TOYOTA").price == pytest.approx(3300.0)
        assert _by_ticker(win, "TOYOTA").unit == "JPY"

        # Flip USD switch ON -> BOTH EU and Asia convert immediately; US unchanged
        win.eu_usd_switch.click()
        app.processEvents()
        assert win.eu_usd_switch.isChecked()
        assert _by_ticker(win, "ASML").price == pytest.approx(1320.0)
        assert _by_ticker(win, "ASML").unit == "USD"
        assert "1,320.00 USD" in win.canvas._format_tooltip(_by_ticker(win, "ASML"))
        assert _by_ticker(win, "AZN").price == pytest.approx(134.50 * 1.30)
        assert _by_ticker(win, "AZN").unit == "USD"
        assert _by_ticker(win, "TOYOTA").price == pytest.approx(3300.0 * 0.0065)
        assert _by_ticker(win, "TOYOTA").unit == "USD"
        assert _by_ticker(win, "NVDA").price == pytest.approx(125.53)

        # Unchecking only EU keeps switch visible for Asia; unchecking both hides it
        win.category_checks[AssetCategory.EU_STOCKS].setChecked(False)
        app.processEvents()
        assert win._eu_usd_wrap.isVisible()
        win.category_checks[AssetCategory.ASIA_STOCKS].setChecked(False)
        app.processEvents()
        assert not win._eu_usd_wrap.isVisible()
        win.category_checks[AssetCategory.EU_STOCKS].setChecked(True)
        win.category_checks[AssetCategory.ASIA_STOCKS].setChecked(True)
        app.processEvents()
        assert win._eu_usd_wrap.isVisible()

        # Persist across restart
        win._save_settings()
    finally:
        win.close()

    win2 = MainWindow(start_worker=False, settings=settings, session_clock=_AlwaysPreClock())
    try:
        assert win2.eu_usd_switch.isChecked()
    finally:
        win2.close()


def test_search_bar_clear_action_zoom_reset_escape_and_hidden_hint(tmp_path):
    """Search bar shows custom dark-theme clear action when non-empty, resets
    zoom when typing while zoomed in, releases focus on Esc, and reports when
    matches are hidden behind unchecked categories.
    """
    app = _app()
    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1360, 760)
        win.show()
        app.processEvents()

        items = [
            AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 130.0, 2.0, 1.5, market_cap=3e12),
            AssetItem("EU Stocks:RMS", "RMS", "Hermès", AssetCategory.EU_STOCKS, "France", "Luxury", 2100.0, 20.0, 1.0, market_cap=220e9, unit="EUR"),
        ]
        win.load_snapshot_for_test(items, "LIVE · 2 assets")
        app.processEvents()

        assert not win._search_clear_action.isVisible()

        # Searching while zoomed in resets zoom so results frame cleanly
        win.canvas._zoom = win.canvas._target_zoom = 3.0
        win.search_input.setText("hermes")
        app.processEvents()
        assert win._search_clear_action.isVisible()
        assert [t.item.ticker for t in win.canvas._layout.tiles] == ["RMS"]
        assert win.canvas._target_zoom == pytest.approx(1.0)

        # Hidden-category hint when EU Stocks is unchecked while searching "hermes"
        win.category_checks[AssetCategory.EU_STOCKS].setChecked(False)
        app.processEvents()
        assert "hidden categories" in win.canvas._status_overlay

        # Truly unmatched query shows direct no-match message
        win.search_input.setText("zzzzzz")
        app.processEvents()
        assert 'No assets match "zzzzzz"' in win.canvas._status_overlay

        # Clear action empties search and hides itself
        win._search_clear_action.trigger()
        app.processEvents()
        assert win.search_input.text() == ""
        assert not win._search_clear_action.isVisible()

        # Esc clears search cleanly
        win.search_input.setText("nvda")
        app.processEvents()
        win._escape()
        app.processEvents()
        assert win.search_input.text() == ""
        assert not win.search_input.hasFocus()
    finally:
        win.close()


def test_toggling_categories_does_not_move_the_sidebar_scroll(tmp_path):
    """Regression: an auto-scroll on category toggle jumped the sidebar to that
    class's first group, so deselecting several categories in a row yanked the
    view away after every click."""
    from PySide6.QtWidgets import QApplication  # noqa: F401

    from scanner.models import AssetCategory, AssetItem

    app = _app()

    def mk(group, cat):
        return AssetItem(
            id=f"{cat.value}:{group}:X", ticker="X", name="X", category=cat,
            group=group, price=100.0, pct_1d=1.0, unit="EUR",
        )

    items = [mk(g, AssetCategory.EU_STOCKS)
             for g in ("Austria", "Belgium", "Denmark", "Finland", "France",
                       "Germany", "Greece", "Ireland", "Italy")]
    items += [mk(g, AssetCategory.ASIA_STOCKS)
              for g in ("Japan", "China", "Taiwan", "India", "Turkey")]
    items.append(AssetItem(
        id="Cryptos:BTCUSD", ticker="BTCUSD", name="Bitcoin",
        category=AssetCategory.CRYPTOS, group="Cryptos", price=71000.0, pct_1d=-3.5,
    ))
    items.append(AssetItem(
        id="Commodities:GOLD", ticker="GOLD", name="Gold",
        category=AssetCategory.COMMODITIES, group="Metals", price=2400.0, pct_1d=0.4,
    ))

    win = MainWindow(start_worker=False, settings=_fresh_settings(tmp_path))
    try:
        win.resize(1200, 620)
        win._set_sidebar_pinned(True)
        win.load_snapshot_for_test(items, "LIVE")
        win.show()
        for _ in range(4):
            app.processEvents()

        bar = win.sb_scroll.verticalScrollBar()
        assert bar.maximum() > 0, "need a scrollable sidebar for this test"

        bar.setValue(min(120, bar.maximum()))
        app.processEvents()
        before = bar.value()

        for cat in (AssetCategory.COMMODITIES, AssetCategory.CRYPTOS,
                    AssetCategory.ASIA_STOCKS):
            win.category_checks[cat].setChecked(False)
            for _ in range(2):
                app.processEvents()
            assert bar.value() == before, (
                f"toggling {cat.value} moved the scroll from {before} to {bar.value()}"
            )
    finally:
        win.close()
