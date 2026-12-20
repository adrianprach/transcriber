"""Tests for parakeet_batch.doctor."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

from parakeet_batch import doctor


def _setup_healthy(tmp_path: Path, monkeypatch) -> Path:
    cfg = tmp_path / "config.json"
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF")
    cfg.write_text(json.dumps({"model_path": str(model)}), encoding="utf-8")
    lib = tmp_path / "libtranscribe.dylib"
    lib.write_bytes(b"lib")
    (tmp_path / "contract.json").write_text(
        json.dumps({"version": "0.6.0", "lane": "metal"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("PARAKEET_BATCH_CONFIG", str(cfg))
    monkeypatch.setenv("PARAKEET_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setattr(doctor.engine, "find_library", lambda: lib)
    monkeypatch.setattr(doctor.audio, "find_ffmpeg", lambda: sys.executable)
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)
    return cfg


def test_doctor_all_required_ok_even_without_node(tmp_path: Path, monkeypatch) -> None:
    cfg = _setup_healthy(tmp_path, monkeypatch)
    report = doctor.run_checks(config_path=cfg)
    assert report["ok"] is True
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["python"]["ok"] is True
    assert by_id["engine"]["ok"] is True and "transcribe.cpp 0.6.0, metal" in by_id["engine"]["detail"]
    assert by_id["ffmpeg"]["ok"] is True
    assert by_id["model"]["ok"] is True
    assert by_id["models_dir"]["ok"] is True
    assert by_id["node"]["ok"] is False and by_id["node"]["required"] is False


def test_doctor_reports_missing_engine_ffmpeg_and_model(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"model_path": str(tmp_path / "gone.gguf")}), encoding="utf-8")
    monkeypatch.setenv("PARAKEET_BATCH_CONFIG", str(cfg))
    monkeypatch.setenv("PARAKEET_MODELS_DIR", str(tmp_path / "models"))

    def missing_lib():
        raise FileNotFoundError("no lib")

    def missing_ffmpeg():
        raise RuntimeError("no ffmpeg")

    monkeypatch.setattr(doctor.engine, "find_library", missing_lib)
    monkeypatch.setattr(doctor.audio, "find_ffmpeg", missing_ffmpeg)
    report = doctor.run_checks(config_path=cfg)
    assert report["ok"] is False
    by_id = {c["id"]: c for c in report["checks"]}
    assert by_id["engine"]["ok"] is False and "fetch-engine" in by_id["engine"]["fix"]
    assert by_id["ffmpeg"]["ok"] is False and "ffmpeg" in by_id["ffmpeg"]["fix"]
    assert by_id["model"]["ok"] is False and "not found" in by_id["model"]["detail"]


def test_doctor_reports_broken_parakeet_ffmpeg(tmp_path: Path, monkeypatch) -> None:
    cfg = _setup_healthy(tmp_path, monkeypatch)
    monkeypatch.setattr(doctor.audio, "find_ffmpeg", lambda: str(tmp_path / "no-such-ffmpeg"))
    report = doctor.run_checks(config_path=cfg)
    assert report["ok"] is False
    ff = next(c for c in report["checks"] if c["id"] == "ffmpeg")
    assert ff["ok"] is False and "missing executable" in ff["detail"]


def test_doctor_format_ascii_and_utf8_and_cli_json(tmp_path: Path, monkeypatch, capsys) -> None:
    cfg = _setup_healthy(tmp_path, monkeypatch)
    report = doctor.run_checks(config_path=cfg)

    utf8_text = doctor.format_report(report, stream=io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
    assert "✓" in utf8_text and "Ready to transcribe." in utf8_text

    ascii_text = doctor.format_report(report, stream=io.TextIOWrapper(io.BytesIO(), encoding="ascii"))
    assert "[ok]" in ascii_text and "[x]" in ascii_text

    assert doctor.main(["--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ok"] is True

    monkeypatch.setattr(doctor.engine, "find_library", lambda: (_ for _ in ()).throw(FileNotFoundError("nope")))
    assert doctor.main(["--json"]) == 1
    parsed2 = json.loads(capsys.readouterr().out)
    assert parsed2["ok"] is False
