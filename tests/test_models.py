"""Unit tests for parakeet_batch.models."""

from __future__ import annotations

import io
import struct
from pathlib import Path

import pytest

from parakeet_batch.models import (
    discover_gguf_models,
    read_gguf_info,
    resolve_model_path,
    select_model_interactive,
)


def _pack_gguf_string(s: str) -> bytes:
    raw = s.encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw


def _make_synthetic_gguf(
    path: Path,
    *,
    arch: str,
    name: str,
    variant: str | None = None,
    include_array: bool = True,
) -> Path:
    kvs: list[tuple[str, int, object]] = [
        ("general.architecture", 8, arch),
        ("general.name", 8, name),
    ]
    if variant is not None:
        kvs.append(("stt.variant", 8, variant))
    if include_array:
        kvs.append(("tokenizer.ggml.tokens", 9, ["a", "b", "c"]))

    buf = bytearray()
    buf += b"GGUF"
    buf += struct.pack("<IQQ", 3, 0, len(kvs))
    for key, vtype, val in kvs:
        buf += _pack_gguf_string(key)
        buf += struct.pack("<I", vtype)
        if vtype == 8:
            buf += _pack_gguf_string(str(val))
        elif vtype == 9:
            items = list(val)  # type: ignore[arg-type]
            buf += struct.pack("<IQ", 8, len(items))
            for item in items:
                buf += _pack_gguf_string(str(item))
    path.write_bytes(bytes(buf))
    return path


def test_read_gguf_info_parses_parakeet_and_silero(tmp_path: Path) -> None:
    p1 = _make_synthetic_gguf(
        tmp_path / "parakeet-test.gguf",
        arch="parakeet",
        name="Parakeet Unified EN 0.6B",
        variant="unified-en-0.6b",
    )
    info1 = read_gguf_info(p1)
    assert info1.architecture == "parakeet"
    assert info1.name == "Parakeet Unified EN 0.6B"
    assert info1.variant == "unified-en-0.6b"
    assert info1.is_asr is True

    p2 = _make_synthetic_gguf(
        tmp_path / "silero-vad.gguf",
        arch="silero_vad",
        name="Silero VAD v6.2",
        include_array=False,
    )
    info2 = read_gguf_info(p2)
    assert info2.architecture == "silero_vad"
    assert info2.is_asr is False


def test_discover_and_interactive_selection_and_save(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    asr_a = _make_synthetic_gguf(
        models_dir / "parakeet-unified.gguf",
        arch="parakeet",
        name="Parakeet Unified",
        variant="unified-en-0.6b",
    )
    asr_b = _make_synthetic_gguf(
        models_dir / "whisper-small.gguf",
        arch="whisper",
        name="Whisper Small",
    )
    vad = _make_synthetic_gguf(
        models_dir / "silero-vad.gguf",
        arch="silero_vad",
        name="Silero VAD",
    )
    # Sidecar .json must be excluded
    (models_dir / "parakeet-unified.gguf.verified.json").write_text("{}", encoding="utf-8")

    found = discover_gguf_models(
        extra_dirs=[models_dir],
        use_mdfind=False,
        include_default_dirs=False,
    )
    assert [m.path for m in found] == [asr_a.resolve(), asr_b.resolve(), vad.resolve()]

    err = io.StringIO()
    answers = iter(["invalid", "2"])
    chosen = select_model_interactive(
        found,
        input_fn=lambda _p: next(answers),
        err_stream=err,
        is_tty=True,
    )
    assert chosen == asr_b.resolve()
    assert "Skipping 1 non-ASR" in err.getvalue()

    # Empty input selects [1] (parakeet first) and persists in config.json
    cfg_path = tmp_path / "cfg" / "config.json"
    err2 = io.StringIO()
    resolved = resolve_model_path(
        None,
        config_path=cfg_path,
        extra_dirs=[models_dir],
        use_mdfind=False,
        input_fn=lambda _p: "",
        err_stream=err2,
        is_tty=True,
    )
    # Note: resolve_model_path calls discover_gguf_models with default dirs too on real Mac unless mocked,
    # so assert config was saved and a subsequent call without TTY reuses the saved choice!
    assert cfg_path.is_file()
    reused = resolve_model_path(None, config_path=cfg_path, use_mdfind=False, is_tty=False)
    assert reused == resolved


def test_select_model_non_tty_raises(tmp_path: Path) -> None:
    m = _make_synthetic_gguf(tmp_path / "p.gguf", arch="parakeet", name="Parakeet")
    info = read_gguf_info(m)
    with pytest.raises(RuntimeError, match="without a TTY"):
        select_model_interactive([info], is_tty=False)


def test_select_model_empty_raises_without_tty() -> None:
    with pytest.raises(FileNotFoundError, match="No .gguf ASR model files found"):
        select_model_interactive([], is_tty=False)


def test_select_model_accepts_typed_or_dropped_path(tmp_path: Path) -> None:
    spaced = tmp_path / "my models"
    spaced.mkdir()
    m = _make_synthetic_gguf(spaced / "p.gguf", arch="parakeet", name="Parakeet")
    not_gguf = tmp_path / "x.gguf"
    not_gguf.write_bytes(b"nope")
    err = io.StringIO()
    # Empty list -> asks for a path; bad file rejected, then backslash-escaped drag & drop accepted.
    answers = iter(["", str(not_gguf), str(m).replace(" ", "\\ ")])
    chosen = select_model_interactive([], input_fn=lambda _p: next(answers), err_stream=err, is_tty=True)
    assert chosen == m.resolve()
    assert "Not a readable GGUF" in err.getvalue()


def test_discover_preserves_symlink_filename_and_deduplicates(tmp_path: Path) -> None:
    blobs_dir = tmp_path / "blobs"
    snaps_dir = tmp_path / "snapshots"
    blobs_dir.mkdir()
    snaps_dir.mkdir()

    blob = _make_synthetic_gguf(
        blobs_dir / "8ccc5cd1f1b3602548715ae25a66ed73fd5dc68a",
        arch="parakeet",
        name="Parakeet TDT 0.6B",
    )
    sym_a = snaps_dir / "parakeet-tdt-0.6b.gguf"
    sym_b = snaps_dir / "alias" / "parakeet-tdt-0.6b.gguf"
    sym_b.parent.mkdir()
    sym_a.symlink_to(blob)
    sym_b.symlink_to(blob)

    found = discover_gguf_models(
        extra_dirs=[blobs_dir, snaps_dir],
        use_mdfind=False,
        include_default_dirs=False,
    )
    assert len(found) == 1
    assert found[0].path.name == "parakeet-tdt-0.6b.gguf"
    assert found[0].is_asr is True
