#!/usr/bin/env python3
"""
Entry point for the Market Heatmap desktop application.
"""

from __future__ import annotations

import argparse
import math
import os
import shutil
import signal
import sys
from datetime import time

from scanner.session import SessionClock
from scanner.ui import run_app

OBSCURA_INSTALL_URL = "https://github.com/h4ckf0r0day/obscura"

MISSING_OBSCURA_MESSAGE = (
    "Obscura not found: {bin_name!r} is not on PATH and not an executable file.\n"
    "\n"
    "This scanner reads live Trading Economics feeds through Obscura, a local\n"
    "headless browser, so it must be installed first (the app launches and\n"
    "manages it automatically - you never run it by hand).\n"
    "\n"
    "Install it from: " + OBSCURA_INSTALL_URL + "\n"
    "The scanner needs a STEALTH build (Windows: the '-stealth' archive from\n"
    "the Releases page; note that scoop's default manifest is non-stealth).\n"
    "\n"
    "If it is already installed somewhere unusual, point this app at it:\n"
    "    python main.py --obscura-bin C:/path/to/obscura.exe"
)


def check_obscura_available(obscura_bin: str) -> None:
    """Fail fast with actionable instructions when Obscura is missing.

    Popen on a missing binary raises an OS-level FileNotFoundError deep in
    the worker startup path, surfacing in the GUI status bar as a cryptic
    localized WinError. A missing prerequisite is a configuration problem:
    check it before Qt launches and print how to fix it instead.
    """
    if os.path.isabs(obscura_bin) or os.sep in obscura_bin or (
        os.path.altsep and os.path.altsep in obscura_bin
    ):
        # An explicit path: only that location counts as installed.
        found = os.path.isfile(obscura_bin) and os.access(obscura_bin, os.X_OK)
    else:
        found = shutil.which(obscura_bin) is not None
    if not found:
        sys.stderr.write(MISSING_OBSCURA_MESSAGE.format(bin_name=obscura_bin) + "\n")
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Finviz-style live US/EU/Asia Stocks, Indexes, Cryptos, Bonds, Currencies & Commodities heatmap."
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="DOM refresh interval in seconds (min 5.0, default: 5.0 or last saved)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print timestamped status and snapshot summaries to stdout",
    )
    parser.add_argument(
        "--refresh-minutes",
        type=float,
        default=45.0,
        help="Silent background tab renewal period in minutes (default: 45.0)",
    )
    parser.add_argument(
        "--recycle-hours",
        type=float,
        default=6.0,
        help="Silent background Obscura process recycle period in hours (default: 6.0)",
    )
    parser.add_argument(
        "--obscura-bin",
        default="obscura",
        help="Path to obscura executable (default: obscura)",
    )
    parser.add_argument(
        "--market-open",
        default="09:30",
        help="US regular session open, Eastern time (default: 09:30)",
    )
    parser.add_argument(
        "--market-close",
        default="16:00",
        help="US regular session close, Eastern time (default: 16:00)",
    )
    args = parser.parse_args()

    def _parse_clock(value: str, flag: str) -> time:
        try:
            hour, _, minute = value.partition(":")
            return time(int(hour), int(minute))
        except (ValueError, TypeError):
            raise SystemExit(f"{flag} must be HH:MM, got {value!r}") from None

    session_clock = SessionClock(
        open_time=_parse_clock(args.market_open, "--market-open"),
        close_time=_parse_clock(args.market_close, "--market-close"),
    )
    if session_clock.open_time >= session_clock.close_time:
        raise SystemExit("--market-open must be earlier than --market-close")

    # Same finiteness rule the poll box and settings restore already enforce:
    # inf/nan pass a plain `> 0` check and would make the fixed-cadence loop
    # sleep forever after one poll.
    if args.interval is not None and not (
        math.isfinite(args.interval) and args.interval > 0
    ):
        raise SystemExit(
            f"--interval must be a finite positive number of seconds, got {args.interval!r}"
        )

    check_obscura_available(args.obscura_bin)

    # A real KeyboardInterrupt handler instead of SIG_DFL: on Windows,
    # SIG_DFL hard-terminates the process WITHOUT running Python atexit, so
    # the obscura child cleanup (atexit-registered close_sync) never ran on
    # Ctrl+C and teardown relied entirely on the child process inheriting
    # the console. With the default handler, Ctrl+C raises KeyboardInterrupt
    # inside app.exec(), run_app turns it into the same graceful close path
    # as the window's X button (stop workers, kill obscura, save settings).
    signal.signal(signal.SIGINT, signal.default_int_handler)
    sys.exit(
        run_app(
            obscura_bin=args.obscura_bin,
            poll_interval=args.interval,
            refresh_minutes=args.refresh_minutes,
            recycle_hours=args.recycle_hours,
            verbose=args.verbose,
            session_clock=session_clock,
        )
    )


if __name__ == "__main__":
    main()
