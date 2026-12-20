"""Unit tests for parakeet_batch.audio."""

from __future__ import annotations

import array
import subprocess
from pathlib import Path

from parakeet_batch.audio import (
    SilenceInterval,
    decode_audio_to_pcm,
    open_pcm_view,
    parse_silencedetect_stderr,
)


def test_parse_silencedetect_stderr_handles_closed_and_trailing_eof() -> None:
    stderr = """
[silencedetect @ 0x1] silence_start: 1.25
[silencedetect @ 0x1] silence_end: 2.75 | silence_duration: 1.5
[silencedetect @ 0x1] silence_start: 9.5
"""
    intervals = parse_silencedetect_stderr(stderr, total_duration_s=11.0)
    assert intervals == [
        SilenceInterval(start_s=1.25, end_s=2.75),
        SilenceInterval(start_s=9.5, end_s=11.0),
    ]


def test_decode_audio_to_pcm_with_real_ffmpeg(tmp_path: Path) -> None:
    # Build a synthetic stereo 44.1 kHz MP4-style or WAV audio: 1.0s tone + 0.6s silence + 1.0s tone
    src_wav = tmp_path / "stereo_44k.wav"
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=44100:duration=1.0",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=stereo:d=0.6",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=660:sample_rate=44100:duration=1.0",
        "-filter_complex",
        "[0:a]aformat=channel_layouts=stereo[a0];[1:a]aformat=channel_layouts=stereo[a1];[2:a]aformat=channel_layouts=stereo[a2];[a0][a1][a2]concat=n=3:v=0:a=1[out]",
        "-map",
        "[out]",
        str(src_wav),
    ]
    subprocess.run(cmd, check=True)

    out_pcm = tmp_path / "decoded.f32"
    dec = decode_audio_to_pcm(src_wav, out_pcm)
    assert dec.sample_rate == 16000
    assert abs(dec.duration_s - 2.6) < 0.05
    assert dec.n_samples == out_pcm.stat().st_size // 4
    assert any(iv.start_s >= 0.9 and iv.end_s <= 1.7 for iv in dec.silences)

    with open_pcm_view(out_pcm) as view:
        assert len(view) == dec.n_samples
        assert view.format == "f"


def test_open_pcm_view_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.f32"
    empty.write_bytes(b"")
    with open_pcm_view(empty) as view:
        assert len(view) == 0


def test_open_pcm_view_values(tmp_path: Path) -> None:
    pcm = tmp_path / "vals.f32"
    arr = array.array("f", [0.1, -0.25, 0.5])
    pcm.write_bytes(arr.tobytes())
    with open_pcm_view(pcm) as view:
        assert len(view) == 3
        assert abs(view[1] - (-0.25)) < 1e-6


def test_find_ffmpeg_prefers_env_then_bundled(tmp_path, monkeypatch) -> None:
    from parakeet_batch import audio

    monkeypatch.setenv("PARAKEET_FFMPEG", "/custom/ffmpeg")
    assert audio.find_ffmpeg() == "/custom/ffmpeg"
    monkeypatch.delenv("PARAKEET_FFMPEG")
    monkeypatch.setattr(audio.shutil, "which", lambda _n: None)
    fake_pkg = tmp_path / "pkg"
    (fake_pkg / "_native").mkdir(parents=True)
    monkeypatch.setattr(audio, "__file__", str(fake_pkg / "audio.py"))
    import pytest

    with pytest.raises(RuntimeError, match="ffmpeg not found"):
        audio.find_ffmpeg()
    exe = fake_pkg / "_native" / ("ffmpeg.exe" if audio.sys.platform == "win32" else "ffmpeg")
    exe.write_bytes(b"")
    assert audio.find_ffmpeg() == str(exe.resolve())
