"""Unit tests for parakeet_batch.config."""

from __future__ import annotations

import json
from pathlib import Path

from parakeet_batch import config


def test_config_roundtrip_and_missing(tmp_path: Path, monkeypatch) -> None:
    cfg_file = tmp_path / "nested" / "config.json"
    monkeypatch.delenv(config.ENV_CONFIG_PATH, raising=False)

    assert config.load_config(cfg_file) == {}
    assert config.get_saved_model(cfg_file) is None

    model_file = tmp_path / "my-model.gguf"
    model_file.write_bytes(b"GGUF")
    written = config.save_model_choice(model_file, cfg_file)

    assert written == cfg_file
    assert cfg_file.is_file()
    loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert loaded["model_path"] == str(model_file.resolve())
    assert config.get_saved_model(cfg_file) == model_file.resolve()


def test_saved_model_missing_on_disk_returns_none(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(json.dumps({"model_path": str(tmp_path / "deleted.gguf")}), encoding="utf-8")
    assert config.get_saved_model(cfg_file) is None


def test_corrupt_config_recovers_to_empty(tmp_path: Path, capsys) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{not valid json", encoding="utf-8")
    assert config.load_config(cfg_file) == {}
    err = capsys.readouterr().err
    assert "ignoring invalid config" in err
