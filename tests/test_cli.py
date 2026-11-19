from __future__ import annotations

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_cli_help_documents_interval_and_verbose():
    out = subprocess.run(
        [sys.executable, str(ROOT / "market_scanner.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0
    assert "--interval" in out.stdout
    # argparse wraps long help across lines — compare whitespace-normalized text
    flat = " ".join(out.stdout.split())
    assert "default: 5.0 or last saved" in flat
    assert "--verbose" in out.stdout
    # Every CLI flag documented in SPEC.md exists
    for flag in ("--refresh-minutes", "--recycle-hours", "--obscura-bin"):
        assert flag in out.stdout
