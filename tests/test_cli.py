"""Unit tests for parakeet_batch.cli."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from parakeet_batch import cli
from parakeet_batch.audio import DecodedAudio
from parakeet_batch.types import TranscriptionChunkResult, Word


def test_parse_formats() -> None:
    assert cli.parse_formats("txt,srt") == ["txt", "srt"]
    assert cli.parse_formats(" JSON , txt , json ") == ["json", "txt"]
    with pytest.raises(ValueError, match="Unsupported format"):
        cli.parse_formats("txt,vtt")
    with pytest.raises(ValueError, match="cannot be empty"):
        cli.parse_formats(" , ")


def test_cli_writes_outputs_next_to_input_and_custom_outdir(tmp_path: Path, monkeypatch) -> None:
    inp = tmp_path / "call.mp4"
    inp.write_bytes(b"dummy")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")

    def fake_decode(in_path: Path, out_pcm: Path, **_kw) -> DecodedAudio:
        out_pcm.write_bytes(b"\x00\x00\x00\x00" * 16000)
        return DecodedAudio(pcm_path=out_pcm, n_samples=16000, sample_rate=16000, duration_s=1.0, silences=[])

    class FakeEngine:
        def __init__(self, *_a, **_kw) -> None:
            self.backend_name = "MTL0"

        def __enter__(self):
            return self

        def __exit__(self, *_exc) -> None:
            return None

        def transcribe_pcm(self, _pcm, **_kw) -> TranscriptionChunkResult:
            return TranscriptionChunkResult(
                text="Hello world.",
                words=[Word("Hello", 100, 400), Word("world.", 450, 800)],
            )

    monkeypatch.setattr(cli, "decode_audio_to_pcm", fake_decode)
    monkeypatch.setattr(cli, "TranscribeEngine", FakeEngine)

    rc = cli.main(["--model", str(model), str(inp)])
    assert rc == 0
    assert (tmp_path / "call.txt").read_text(encoding="utf-8") == "Hello world.\n"
    assert "Hello world." in (tmp_path / "call.srt").read_text(encoding="utf-8")
    assert not (tmp_path / "call.json").exists()

    out_dir = tmp_path / "out"
    rc2 = cli.main(["--model", str(model), str(inp), "-o", str(out_dir), "--format", "json,srt", "-q"])
    assert rc2 == 0
    assert (out_dir / "call.srt").is_file()
    data = json.loads((out_dir / "call.json").read_text(encoding="utf-8"))
    assert data["text"] == "Hello world."
    assert data["backend"] == "MTL0"
