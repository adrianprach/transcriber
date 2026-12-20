"""Environment health checks for parakeet-batch (`parakeet-batch doctor`)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence, TextIO

from . import audio, config, engine

MIN_PYTHON = (3, 9)


def _default_models_dir() -> Path:
    """Resolve the default models download directory, tolerating catalog.py not existing yet."""
    try:
        from . import catalog

        fn = getattr(catalog, "default_models_dir", None)
        if callable(fn):
            return Path(fn())
    except Exception:
        pass
    env_val = os.environ.get("PARAKEET_MODELS_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / ".local" / "share" / "models" / "parakeet-batch"


def _setup_hint() -> str:
    if sys.platform == "win32":
        return r".\setup.ps1"
    return "./setup.sh"


def _ffmpeg_fix_hint() -> str:
    if sys.platform == "darwin":
        return "Run ./setup.sh or install with: brew install ffmpeg"
    if sys.platform == "win32":
        return r"Run .\setup.ps1 or install with: winget install Gyan.FFmpeg"
    return "Run ./setup.sh or install with: sudo apt install ffmpeg (or dnf/pacman)"


def _read_contract_info(lib_path: Path) -> str | None:
    contract_path = lib_path.parent / "contract.json"
    if not contract_path.is_file():
        return None
    try:
        data = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("version")
    lane = data.get("lane")
    parts = []
    if isinstance(version, str) and version.strip():
        parts.append(f"transcribe.cpp {version.strip()}")
    if isinstance(lane, str) and lane.strip():
        parts.append(lane.strip())
    return ", ".join(parts) if parts else None


def _check_python() -> dict[str, Any]:
    ver = sys.version_info
    ok = (ver.major, ver.minor) >= MIN_PYTHON
    ver_str = f"{ver.major}.{ver.minor}.{ver.micro}"
    return {
        "id": "python",
        "ok": ok,
        "required": True,
        "detail": f"Python {ver_str} ({sys.executable})",
        "fix": None if ok else f"Install Python >= 3.9 (or run {_setup_hint()} to install via uv).",
    }


def _check_engine() -> dict[str, Any]:
    try:
        lib_path = engine.find_library()
    except FileNotFoundError:
        return {
            "id": "engine",
            "ok": False,
            "required": True,
            "detail": "libtranscribe not found",
            "fix": (
                f"Run `uv run parakeet-batch fetch-engine` (or `{_setup_hint()}`). "
                "To compile from source instead, run `./scripts/build_engine.sh`."
            ),
        }
    contract = _read_contract_info(lib_path)
    detail = f"{lib_path} ({contract})" if contract else str(lib_path)
    return {
        "id": "engine",
        "ok": True,
        "required": True,
        "detail": detail,
        "fix": None,
    }


def _check_ffmpeg() -> dict[str, Any]:
    try:
        ffmpeg_path = audio.find_ffmpeg()
    except RuntimeError:
        return {
            "id": "ffmpeg",
            "ok": False,
            "required": True,
            "detail": "ffmpeg not found",
            "fix": _ffmpeg_fix_hint(),
        }
    # If PARAKEET_FFMPEG was set to a custom value, make sure it actually resolves.
    p = Path(ffmpeg_path).expanduser()
    if not p.is_file() and shutil.which(ffmpeg_path) is None:
        return {
            "id": "ffmpeg",
            "ok": False,
            "required": True,
            "detail": f"PARAKEET_FFMPEG points to missing executable: {ffmpeg_path}",
            "fix": f"Unset PARAKEET_FFMPEG or point it to a valid ffmpeg binary ({_ffmpeg_fix_hint()}).",
        }
    return {
        "id": "ffmpeg",
        "ok": True,
        "required": True,
        "detail": str(ffmpeg_path),
        "fix": None,
    }


def _check_default_model(config_path: Path | None = None) -> dict[str, Any]:
    cfg = config.load_config(config_path)
    raw = cfg.get("model_path")
    if isinstance(raw, str) and raw.strip():
        candidate = Path(raw).expanduser()
        if candidate.is_file():
            return {
                "id": "model",
                "ok": True,
                "required": True,
                "detail": str(candidate),
                "fix": None,
            }
        return {
            "id": "model",
            "ok": False,
            "required": True,
            "detail": f"saved default model not found: {candidate}",
            "fix": "Run `uv run parakeet-batch download-model --set-default` or `parakeet-batch --choose-model`.",
        }
    return {
        "id": "model",
        "ok": False,
        "required": True,
        "detail": "no default model configured",
        "fix": (
            "Run `uv run parakeet-batch download-model --set-default` "
            "(or pick a local .gguf via `parakeet-batch --choose-model` or `parakeet-batch ui`)."
        ),
    }


def _check_models_dir() -> dict[str, Any]:
    mdir = _default_models_dir()
    if mdir.is_dir():
        try:
            count = sum(1 for p in mdir.rglob("*.gguf") if p.is_file())
        except OSError:
            count = 0
        suffix = f"{count} .gguf file" + ("" if count == 1 else "s")
        return {
            "id": "models_dir",
            "ok": True,
            "required": False,
            "detail": f"{mdir} ({suffix})",
            "fix": None,
        }
    if mdir.exists():
        return {
            "id": "models_dir",
            "ok": False,
            "required": False,
            "detail": f"{mdir} exists but is not a directory",
            "fix": f"Remove or rename {mdir}, or set PARAKEET_MODELS_DIR to a directory.",
        }
    return {
        "id": "models_dir",
        "ok": True,
        "required": False,
        "detail": f"{mdir} (not created yet; created automatically on download)",
        "fix": None,
    }


def _node_version(node_bin: str) -> str | None:
    try:
        proc = subprocess.run(
            [node_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode == 0:
        ver = proc.stdout.strip()
        if ver:
            return ver
    return None


def _check_node() -> dict[str, Any]:
    node_bin = shutil.which("node")
    pnpm_bin = shutil.which("pnpm")
    if node_bin:
        ver = _node_version(node_bin)
        ver_part = f" {ver}" if ver else ""
        pnpm_part = ", pnpm found" if pnpm_bin else ", pnpm not found"
        return {
            "id": "node",
            "ok": True,
            "required": False,
            "detail": f"{node_bin}{ver_part}{pnpm_part} (optional, for UI development)",
            "fix": None,
        }
    ui_dev_flag = "-WithUiDev" if sys.platform == "win32" else "--with-ui-dev"
    return {
        "id": "node",
        "ok": False,
        "required": False,
        "detail": "not installed (optional, for UI development)",
        "fix": f"Only needed to modify web/. Run `{_setup_hint()} {ui_dev_flag}`.",
    }


def run_checks(config_path: Path | None = None) -> dict[str, Any]:
    """Run all environment checks and return the structured report dict."""
    checks = [
        _check_python(),
        _check_engine(),
        _check_ffmpeg(),
        _check_default_model(config_path=config_path),
        _check_models_dir(),
        _check_node(),
    ]
    overall_ok = all(item["ok"] for item in checks if item["required"])
    return {"ok": overall_ok, "checks": checks}


_LABELS: dict[str, str] = {
    "python": "Python",
    "engine": "Engine",
    "ffmpeg": "FFmpeg",
    "model": "Default model",
    "models_dir": "Models dir",
    "node": "Node.js",
}


def _symbols(stream: TextIO) -> tuple[str, str]:
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        "✓✗".encode(enc)
        return "✓", "✗"
    except (LookupError, UnicodeEncodeError):
        return "[ok]", "[x]"


def format_report(report: dict[str, Any], *, stream: TextIO = sys.stdout) -> str:
    """Format a doctor report as a human-readable checklist."""
    ok_sym, fail_sym = _symbols(stream)
    lines: list[str] = ["parakeet-batch doctor", ""]
    for item in report["checks"]:
        label = _LABELS.get(item["id"], item["id"])
        sym = ok_sym if item["ok"] else fail_sym
        lines.append(f"  {sym} {label}: {item['detail']}")
        if not item["ok"] and item.get("fix"):
            lines.append(f"      Fix: {item['fix']}")
    lines.append("")
    if report["ok"]:
        lines.append("Ready to transcribe.")
    else:
        lines.append("Some required checks failed. Apply the fixes above and re-run `parakeet-batch doctor`.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parakeet-batch doctor",
        description="Check Python, native engine, ffmpeg, default model, and optional UI dev tools.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON report",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    report = run_checks()
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report, stream=sys.stdout))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
