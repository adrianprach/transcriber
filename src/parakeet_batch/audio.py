"""FFmpeg audio/video decoding to 16 kHz mono float32 PCM + silence detection."""

from __future__ import annotations

import mmap
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

SAMPLE_RATE = 16000

_SILENCE_START_RE = re.compile(r"silence_start:\s*([-+]?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([-+]?\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class SilenceInterval:
    """A detected quiet interval in seconds."""

    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_s - self.start_s)


@dataclass(frozen=True)
class DecodedAudio:
    """Decoded 16 kHz mono f32le PCM file and detected silence regions."""

    pcm_path: Path
    n_samples: int
    sample_rate: int
    duration_s: float
    silences: list[SilenceInterval]


def parse_silencedetect_stderr(
    stderr_text: str,
    total_duration_s: float | None = None,
) -> list[SilenceInterval]:
    """Parse ffmpeg `silencedetect` log lines into SilenceInterval objects."""
    intervals: list[SilenceInterval] = []
    open_start: float | None = None

    for line in stderr_text.splitlines():
        if "silencedetect" not in line:
            continue
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            open_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            end_s = max(0.0, float(m_end.group(1)))
            start_s = open_start if open_start is not None else 0.0
            if end_s > start_s:
                intervals.append(SilenceInterval(start_s=start_s, end_s=end_s))
            open_start = None

    if open_start is not None and total_duration_s is not None and total_duration_s > open_start:
        intervals.append(SilenceInterval(start_s=open_start, end_s=total_duration_s))

    return intervals


def _format_ffmpeg_error(stderr_text: str) -> str:
    lines = [
        line.strip()
        for line in stderr_text.splitlines()
        if line.strip() and "silencedetect" not in line
    ]
    if not lines:
        return "ffmpeg exited with an error and no diagnostic output."
    return "\n".join(lines[-8:])


def find_ffmpeg() -> str:
    """Return the ffmpeg to use: $PARAKEET_FFMPEG, then one bundled in _native/, then PATH."""
    env_val = os.environ.get("PARAKEET_FFMPEG", "").strip()
    if env_val:
        return env_val
    exe = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    bundled = Path(__file__).resolve().parent / "_native" / exe
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffmpeg")
    if found is None:
        raise RuntimeError(
            "ffmpeg not found. Run `./setup.sh` (macOS/Linux) or `.\\setup.ps1` (Windows), "
            "install it manually (macOS: 'brew install ffmpeg', Linux: 'sudo apt install ffmpeg', "
            "Windows: 'winget install Gyan.FFmpeg'), or set PARAKEET_FFMPEG=/path/to/ffmpeg."
        )
    return found


def decode_audio_to_pcm(
    input_path: Path,
    out_pcm_path: Path,
    *,
    silence_noise_db: float = -35.0,
    silence_min_dur_s: float = 0.25,
) -> DecodedAudio:
    """Decode any audio/video container to 16 kHz mono f32le PCM with silence detection."""
    src = Path(input_path).expanduser()
    if not src.is_file():
        raise FileNotFoundError(f"Input media file not found: {src}")

    ffmpeg_bin = find_ffmpeg()

    out_pcm_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "info",
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-af",
        f"silencedetect=noise={silence_noise_db:g}dB:d={silence_min_dur_s:g}",
        "-f",
        "f32le",
        str(out_pcm_path),
    ]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed decoding {src}:\n{_format_ffmpeg_error(proc.stderr)}")

    if not out_pcm_path.is_file():
        raise RuntimeError(f"ffmpeg did not produce output PCM file: {out_pcm_path}")

    byte_size = out_pcm_path.stat().st_size
    n_samples = byte_size // 4
    duration_s = n_samples / float(SAMPLE_RATE)
    silences = parse_silencedetect_stderr(proc.stderr, total_duration_s=duration_s)

    return DecodedAudio(
        pcm_path=out_pcm_path,
        n_samples=n_samples,
        sample_rate=SAMPLE_RATE,
        duration_s=duration_s,
        silences=silences,
    )


@contextmanager
def open_pcm_view(pcm_path: Path) -> Iterator[memoryview]:
    """Memory-map an f32le PCM file and yield a 1-D float memoryview (`memoryview.cast('f')`)."""
    size = pcm_path.stat().st_size
    if size < 4:
        empty = memoryview(b"").cast("f")
        try:
            yield empty
        finally:
            empty.release()
        return

    with pcm_path.open("rb") as fh:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        raw_mv = memoryview(mm)
        usable_bytes = (size // 4) * 4
        if usable_bytes != size:
            trimmed = raw_mv[:usable_bytes]
            fview = trimmed.cast("f")
            trimmed.release()
        else:
            fview = raw_mv.cast("f")
        raw_mv.release()
        try:
            yield fview
        finally:
            fview.release()
            mm.close()
