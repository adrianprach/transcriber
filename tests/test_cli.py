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


class _FakeStdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


class _FakeStdout(_FakeStdin):
    def write(self, _s: str) -> int:
        return 0

    def flush(self) -> None:
        pass


def _set_tty(monkeypatch, stdin: bool, stdout: bool) -> None:
    monkeypatch.setattr(cli.sys, "stdin", _FakeStdin(tty=stdin))
    monkeypatch.setattr(cli.sys, "stdout", _FakeStdout(tty=stdout))
    monkeypatch.delattr(cli.sys, "frozen", raising=False)


def _patch_run_interactive(monkeypatch) -> list:
    import parakeet_batch.interactive as interactive

    calls: list = []

    def fake_run_interactive(opts, cli_model=None) -> int:
        calls.append((opts, cli_model))
        return 5

    monkeypatch.setattr(interactive, "run_interactive", fake_run_interactive)
    return calls


def _patch_ui_main(monkeypatch) -> list:
    from parakeet_batch.ui import server as ui_server

    calls: list = []

    def fake_ui_main(argv=None) -> int:
        calls.append(list(argv) if argv is not None else None)
        return 7

    monkeypatch.setattr(ui_server, "main", fake_ui_main)
    return calls


def test_ui_subcommand_dispatches_remaining_args(tmp_path: Path, monkeypatch) -> None:
    calls = _patch_ui_main(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["ui", "--port", "8765", "--no-browser"]) == 7
    assert calls == [["--port", "8765", "--no-browser"]]


def test_file_named_ui_is_treated_as_input(tmp_path: Path, monkeypatch) -> None:
    calls = _patch_ui_main(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ui").write_bytes(b"not really audio")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    seen: dict = {}

    def fake_transcribe_files(inputs, opts) -> int:
        seen["inputs"] = list(inputs)
        seen["model"] = opts.model_path
        return 0

    monkeypatch.setattr(cli, "transcribe_files", fake_transcribe_files)
    assert cli.main(["ui", "--model", str(model)]) == 0
    assert calls == []
    assert seen["inputs"] == [(tmp_path / "ui").resolve()]
    assert seen["model"] == model.resolve()


def test_frozen_binary_no_args_without_tty_starts_ui(monkeypatch) -> None:
    calls = _patch_ui_main(monkeypatch)
    monkeypatch.setattr(cli.sys, "stdin", _FakeStdin(tty=False))
    monkeypatch.setattr(cli.sys, "frozen", True, raising=False)
    assert cli.main([]) == 7
    assert calls == [[]]


def test_frozen_binary_no_args_with_tty_starts_ui(monkeypatch) -> None:
    calls = _patch_ui_main(monkeypatch)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.setattr(cli.sys, "frozen", True, raising=False)
    assert cli.main([]) == 7
    assert calls == [[]]


def test_no_args_in_terminal_starts_ui(monkeypatch) -> None:
    ui_calls = _patch_ui_main(monkeypatch)
    interactive_calls = _patch_run_interactive(monkeypatch)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    assert cli.main([]) == 7
    assert ui_calls == [[]]
    assert interactive_calls == []


@pytest.mark.parametrize(("stdin_tty", "stdout_tty"), [(False, False), (False, True), (True, False)])
def test_no_args_without_terminal_prints_usage_and_fails(monkeypatch, capsys, stdin_tty, stdout_tty) -> None:
    ui_calls = _patch_ui_main(monkeypatch)
    interactive_calls = _patch_run_interactive(monkeypatch)
    _set_tty(monkeypatch, stdin=stdin_tty, stdout=stdout_tty)
    assert cli.main([]) == 2
    assert ui_calls == []
    assert interactive_calls == []
    err = capsys.readouterr().err
    assert "usage: parakeet-batch" in err
    assert "parakeet-batch cli" in err
    assert len(err.splitlines()) <= 8


def test_cli_subcommand_starts_guided_mode_with_flags(tmp_path: Path, monkeypatch) -> None:
    ui_calls = _patch_ui_main(monkeypatch)
    interactive_calls = _patch_run_interactive(monkeypatch)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    monkeypatch.chdir(tmp_path)
    model = tmp_path / "m.gguf"
    assert cli.main(["cli", "-m", str(model), "--format", "json", "-o", str(tmp_path / "out")]) == 5
    assert ui_calls == []
    [(opts, cli_model)] = interactive_calls
    assert cli_model == model
    assert opts.formats == ["json"]
    assert opts.output_dir == tmp_path / "out"


def test_cli_subcommand_without_tty_errors(tmp_path: Path, monkeypatch, capsys) -> None:
    interactive_calls = _patch_run_interactive(monkeypatch)
    _set_tty(monkeypatch, stdin=False, stdout=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli.main(["cli"])
    assert exc.value.code == 2
    assert interactive_calls == []
    assert "needs a terminal" in capsys.readouterr().err


def test_cli_subcommand_with_inputs_transcribes_directly(tmp_path: Path, monkeypatch) -> None:
    interactive_calls = _patch_run_interactive(monkeypatch)
    monkeypatch.chdir(tmp_path)
    inp = tmp_path / "rec.wav"
    inp.write_bytes(b"audio")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    seen: dict = {}
    monkeypatch.setattr(cli, "transcribe_files", lambda inputs, opts: (seen.update(inputs=list(inputs)) or 0))
    assert cli.main(["cli", "-m", str(model), str(inp)]) == 0
    assert interactive_calls == []
    assert seen["inputs"] == [inp.resolve()]


def test_file_named_cli_is_treated_as_input(tmp_path: Path, monkeypatch) -> None:
    interactive_calls = _patch_run_interactive(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "cli").write_bytes(b"audio")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    seen: dict = {}
    monkeypatch.setattr(cli, "transcribe_files", lambda inputs, opts: (seen.update(inputs=list(inputs)) or 0))
    assert cli.main(["cli", "--model", str(model)]) == 0
    assert interactive_calls == []
    assert seen["inputs"] == [(tmp_path / "cli").resolve()]


def test_python_dash_m_no_args_without_terminal_exits_fast(tmp_path: Path) -> None:
    import subprocess
    import sys

    proc = subprocess.run(
        [sys.executable, "-m", "parakeet_batch"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        cwd=str(tmp_path),
        check=False,
    )
    assert proc.returncode == 2
    assert "usage: parakeet-batch" in proc.stderr
    assert "UI running" not in proc.stdout


def test_interactive_flag_without_tty_still_errors(monkeypatch, capsys) -> None:
    calls = _patch_ui_main(monkeypatch)
    monkeypatch.setattr(cli.sys, "stdin", _FakeStdin(tty=False))
    with pytest.raises(SystemExit) as exc:
        cli.main(["-i"])
    assert exc.value.code == 2
    assert calls == []
    assert "needs a terminal" in capsys.readouterr().err


def test_interactive_flag_with_tty_starts_guided_mode(monkeypatch) -> None:
    ui_calls = _patch_ui_main(monkeypatch)
    interactive_calls = _patch_run_interactive(monkeypatch)
    _set_tty(monkeypatch, stdin=True, stdout=True)
    assert cli.main(["-i"]) == 5
    assert ui_calls == []
    assert len(interactive_calls) == 1


def test_other_subcommands_dispatch(tmp_path: Path, monkeypatch) -> None:
    from parakeet_batch import doctor, fetch_engine

    monkeypatch.chdir(tmp_path)
    seen: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(fetch_engine, "main", lambda argv=None: (seen.append(("fetch-engine", list(argv or []))) or 11))
    monkeypatch.setattr(doctor, "main", lambda argv=None: (seen.append(("doctor", list(argv or []))) or 12))
    assert cli.main(["fetch-engine", "--dry-run"]) == 11
    assert cli.main(["doctor", "--json"]) == 12
    assert seen == [("fetch-engine", ["--dry-run"]), ("doctor", ["--json"])]

    import sys
    import types

    fake_catalog = types.ModuleType("parakeet_batch.catalog")
    fake_catalog.main = lambda argv=None: (seen.append(("download-model", list(argv or []))) or 13)
    monkeypatch.setitem(sys.modules, "parakeet_batch.catalog", fake_catalog)
    assert cli.main(["download-model", "--list"]) == 13
    assert seen[-1] == ("download-model", ["--list"])


def test_file_named_doctor_is_treated_as_input(tmp_path: Path, monkeypatch) -> None:
    from parakeet_batch import doctor

    called: list = []
    monkeypatch.setattr(doctor, "main", lambda argv=None: (called.append(argv) or 99))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "doctor").write_bytes(b"audio")
    model = tmp_path / "m.gguf"
    model.write_bytes(b"GGUF")
    seen: dict = {}
    monkeypatch.setattr(cli, "transcribe_files", lambda inputs, opts: (seen.update(inputs=list(inputs)) or 0))
    assert cli.main(["doctor", "--model", str(model)]) == 0
    assert called == []
    assert seen["inputs"] == [(tmp_path / "doctor").resolve()]
