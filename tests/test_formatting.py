"""Unit tests for parakeet_batch.formatting."""

from __future__ import annotations

import json
from pathlib import Path

from parakeet_batch.formatting import (
    build_cues,
    format_json,
    format_srt,
    format_srt_timestamp,
    format_txt,
)
from parakeet_batch.types import Word


def test_format_srt_timestamp() -> None:
    assert format_srt_timestamp(0) == "00:00:00,000"
    assert format_srt_timestamp(65_432) == "00:01:05,432"
    assert format_srt_timestamp(3_723_009) == "01:02:03,009"


def test_format_txt_inserts_paragraph_breaks_on_long_pauses() -> None:
    words = [
        Word("First", 0, 300),
        Word("sentence.", 350, 700),
        Word("Second", 1000, 1300),
        Word("sentence.", 1350, 1700),
        Word("New", 4500, 4800),
        Word("paragraph.", 4850, 5200),
    ]
    txt = format_txt(words, paragraph_pause_ms=2500)
    assert txt == "First sentence. Second sentence.\n\nNew paragraph.\n"


def test_build_cues_and_format_srt_and_json(tmp_path: Path) -> None:
    words = [
        Word("Hello", 100, 400),
        Word("everyone,", 450, 800),
        Word("welcome", 850, 1200),
        Word("to", 1250, 1350),
        Word("the", 1400, 1500),
        Word("quarterly", 1550, 1950),
        Word("engineering", 2000, 2500),
        Word("review.", 2550, 2900),
        Word("Let's", 4000, 4300),
        Word("begin.", 4350, 4700),
    ]
    cues = build_cues(words, max_line_chars=36, max_chars=72, pause_split_ms=800, total_duration_ms=5000)
    assert len(cues) == 2
    assert cues[0].start_ms < cues[0].end_ms <= cues[1].start_ms < cues[1].end_ms <= 5000
    assert "\n" in cues[0].text

    srt = format_srt(cues)
    assert "00:00:00,100 --> 00:00:02,900" in srt
    assert "00:00:04,000 --> 00:00:04,700" in srt

    js = format_json(
        input_path=tmp_path / "meeting.mp4",
        model_path=tmp_path / "model.gguf",
        backend="MTL0",
        duration_s=5.0,
        elapsed_s=0.1,
        text="Hello everyone.",
        cues=cues,
        words=words,
    )
    parsed = json.loads(js)
    assert parsed["speedup_x"] == 50.0
    assert len(parsed["words"]) == len(words)
    assert len(parsed["segments"]) == 2
