"""Checks for setup.sh, install.sh, and setup.ps1 (dry-run only; installs nothing)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP_SH = ROOT / "setup.sh"
INSTALL_SH = ROOT / "install.sh"
SETUP_PS1 = ROOT / "setup.ps1"


def test_shell_scripts_syntax_and_executable() -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    for script in (SETUP_SH, INSTALL_SH):
        assert script.is_file()
        proc = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "flags",
    [
        ["--dry-run"],
        ["--check"],
        ["--dry-run", "--with-ui-dev"],
        ["--help"],
    ],
)
def test_setup_sh_dry_run_makes_no_changes(tmp_path: Path, flags: list[str]) -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    cfg = tmp_path / "config.json"
    env = {"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(tmp_path), "PARAKEET_BATCH_CONFIG": str(cfg)}
    proc = subprocess.run(
        ["bash", str(SETUP_SH), *flags],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not cfg.exists()
    if "--help" in flags:
        assert "Usage: ./setup.sh" in proc.stdout
    else:
        assert "How to launch:" in proc.stdout
        assert "parakeet-batch ui" in proc.stdout


def test_setup_ps1_contract_and_balanced_braces() -> None:
    assert SETUP_PS1.is_file()
    text = SETUP_PS1.read_text(encoding="utf-8")
    for token in ("-Yes", "-DryRun", "-Check", "-WithUiDev", "-NoModel", "fetch-engine", "download-model", "parakeet-batch ui"):
        assert token in text, f"missing {token} in setup.ps1"
    # Lightweight sanity check for balanced braces outside comments/heredocs.
    assert text.count("{") == text.count("}")
    assert text.count("(") == text.count(")")
