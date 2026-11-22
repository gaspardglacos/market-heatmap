#!/usr/bin/env python3
"""
Entry point for the Obscura Market Heatmap Scanner desktop application.
"""

from __future__ import annotations

import argparse
import signal
import sys
from datetime import time

from scanner.session import SessionClock
from scanner.ui import run_app


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Finviz-style live Stocks, Indexes, Cryptos, Bonds, Currencies & Commodities heatmap powered by Obscura."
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

    signal.signal(signal.SIGINT, signal.SIG_DFL)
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
