from __future__ import annotations

import os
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


def test_cli_without_obscura_prints_install_instructions(monkeypatch):
    """A cloner who has not installed Obscura must be told how, not shown a
    localized WinError. Hermetic: PATH is stripped and --obscura-bin points
    at a nonexistent file, so the preflight cannot find any real binary.
    """
    monkeypatch.delenv("PATHEXT", raising=False)
    out = subprocess.run(
        [
            sys.executable,
            str(ROOT / "market_scanner.py"),
            "--obscura-bin",
            "definitely-not-a-real-browser-binary-xyz",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PATH": str(ROOT)},  # no system PATH -> no real obscura
    )
    assert out.returncode == 1
    # The message names the missing binary, links the install repo, says
    # which build flavor is required, and documents --obscura-bin.
    assert "Obscura not found" in out.stderr
    assert "definitely-not-a-real-browser-binary-xyz" in out.stderr
    assert "https://github.com/h4ckf0r0day/obscura" in out.stderr
    assert "stealth" in out.stderr.lower()
    assert "--obscura-bin" in out.stderr
    # No Qt started: nothing on stdout, and no traceback leaked to stderr.
    assert out.stdout == ""
    assert "Traceback" not in out.stderr
