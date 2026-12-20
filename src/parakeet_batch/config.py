"""Persistent configuration management for parakeet-batch."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ENV_CONFIG_PATH = "PARAKEET_BATCH_CONFIG"


def get_config_path(override: Path | None = None) -> Path:
    """Return the path to config.json, respecting explicit overrides and env vars."""
    if override is not None:
        return Path(override).expanduser()
    env_val = os.environ.get(ENV_CONFIG_PATH, "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / ".config" / "parakeet-batch" / "config.json"


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load config.json, returning an empty dict if missing or corrupted."""
    path = get_config_path(config_path)
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Warning: ignoring invalid config at {path}: {exc}", file=sys.stderr)
        return {}
    if not isinstance(data, dict):
        print(f"Warning: ignoring non-object config at {path}", file=sys.stderr)
        return {}
    return data


def save_config(data: dict[str, Any], config_path: Path | None = None) -> Path:
    """Atomically write config dictionary to disk and return its path."""
    path = get_config_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def get_saved_model(config_path: Path | None = None) -> Path | None:
    """Return the saved model Path from config.json if it exists on disk."""
    cfg = load_config(config_path)
    raw = cfg.get("model_path")
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return candidate
    return None


def save_model_choice(model_path: Path, config_path: Path | None = None) -> Path:
    """Persist the user's selected model path in config.json."""
    cfg = load_config(config_path)
    cfg["model_path"] = str(Path(model_path).expanduser().resolve())
    return save_config(cfg, config_path)
