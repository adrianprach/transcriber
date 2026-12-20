"""Tests for the guided interactive mode and multi-input CLI handling."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from parakeet_batch import cli, config, interactive
from parakeet_batch.audio import DecodedAudio
from parakeet_batch.types import TranscriptionChunkResult, Word


class FakeEngine:
    loads = 0

    def __init__(self, *_a, **_kw) -> None:
        FakeEngine.loads += 1
        self.backend_name = "CPU"

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def transcribe_pcm(self, _pcm, **_kw) -> TranscriptionChunkResult:
        return TranscriptionChunkResult(text="Hi there.", words=[Word("Hi", 0, 300), Word("there.", 350, 700)])


def _fake_decode(_in: Path, out_pcm: Path, **_kw) -> DecodedAudio:
    out_pcm.write_bytes(b"\x00" * 4 * 16000)
    return DecodedAudio(pcm_path=out_pcm, n_samples=16000, sample_rate=16000, duration_s=1.0, silences=[])


@pytest.fixture
def fake_pipeline(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(cli, "decode_audio_to_pcm", _fake_decode)
    monkeypatch.setattr(cli, "TranscribeEngine", FakeEngine)
    monkeypatch.setenv(config.ENV_CONFIG_PATH, str(tmp_path / "cfg" / "config.json"))
    FakeEngine.loads = 0


def test_split_dropped_paths(tmp_path: Path) -> None:
    a = tmp_path / "my file.mp3"
    a.write_bytes(b"x")
    b = tmp_path / "b.wav"
    b.write_bytes(b"x")
    assert interactive.split_dropped_paths(str(a)) == [a]  # unescaped path with a space
    assert interactive.split_dropped_paths(f"'{a}' {b}") == [a, b]
    assert interactive.split_dropped_paths(str(a).replace(" ", "\\ ") + f" {b}") == [a, b]
    assert interactive.split_dropped_paths("   ") == []


def test_collect_inputs_expands_folders(tmp_path: Path) -> None:
    (tmp_path / "a.mp4").write_bytes(b"x")
    (tmp_path / "b.M4A").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / ".hidden.wav").write_bytes(b"x")
    found = cli.collect_inputs([tmp_path, tmp_path / "a.mp4"])
    assert [p.name for p in found] == ["a.mp4", "b.M4A"]
    with pytest.raises(FileNotFoundError):
        cli.collect_inputs([tmp_path / "missing.wav"])


def test_cli_multiple_inputs_load_model_once(tmp_path: Path, fake_pipeline) -> None:
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    a, b = tmp_path / "a.wav", tmp_path / "b.mp4"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    assert cli.main(["-m", str(model), "-q", str(a), str(b)]) == 0
    assert FakeEngine.loads == 1
    assert (tmp_path / "a.txt").read_text() == "Hi there.\n"
    assert (tmp_path / "b.srt").is_file()


def test_set_model_saves_config(tmp_path: Path, fake_pipeline) -> None:
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    assert cli.main(["--set-model", str(model)]) == 0
    assert config.get_saved_model() == model.resolve()
    assert cli.main(["--set-model", str(tmp_path / "nope.gguf")]) == 1


def test_interactive_session(tmp_path: Path, fake_pipeline) -> None:
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    config.save_model_choice(model)
    clip = tmp_path / "meeting clip.m4a"
    clip.write_bytes(b"x")
    out_dir = tmp_path / "out"

    answers = iter(
        [
            "",  # use saved model
            str(tmp_path / "missing.wav"),  # rejected
            str(clip).replace(" ", "\\ "),  # drag & drop (escaped)
            str(out_dir),  # output folder
            "txt,json",  # formats
            "n",  # no more files
        ]
    )
    err = io.StringIO()
    opts = cli.RunOptions(model_path=Path())
    rc = interactive.run_interactive(opts, input_fn=lambda _p: next(answers), out=err)
    assert rc == 0, err.getvalue()
    assert (out_dir / "meeting clip.txt").read_text() == "Hi there.\n"
    assert (out_dir / "meeting clip.json").is_file()
    assert not (out_dir / "meeting clip.srt").exists()
    assert "Input not found" in err.getvalue()


def test_interactive_ctrl_c_exits_cleanly(tmp_path: Path, fake_pipeline) -> None:
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    config.save_model_choice(model)

    def boom(_p: str) -> str:
        raise KeyboardInterrupt

    err = io.StringIO()
    rc = interactive.run_interactive(cli.RunOptions(model_path=Path()), cli_model=None, input_fn=boom, out=err)
    assert rc == 130
