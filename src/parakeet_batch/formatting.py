"""Transcript formatting for TXT, SRT, and JSON outputs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .types import Word

_SENTENCE_END_RE = re.compile(r"[.?!][\"')\]”’]*$")


@dataclass(frozen=True)
class SubtitleCue:
    """A single SRT subtitle cue."""

    index: int
    start_ms: int
    end_ms: int
    text: str


def _ends_sentence(word_text: str) -> bool:
    return bool(_SENTENCE_END_RE.search(word_text.strip()))


def format_txt(
    words: Sequence[Word],
    *,
    paragraph_pause_ms: int = 2500,
    hard_pause_ms: int = 4000,
) -> str:
    """Format recognized words as readable plain text with pause-based paragraph breaks."""
    if not words:
        return ""

    paragraphs: list[list[str]] = [[words[0].text.strip()]]
    prev = words[0]
    for w in words[1:]:
        token = w.text.strip()
        if not token:
            continue
        gap = w.start_ms - prev.end_ms
        if gap >= hard_pause_ms or (gap >= paragraph_pause_ms and _ends_sentence(prev.text)):
            paragraphs.append([token])
        else:
            paragraphs[-1].append(token)
        prev = w

    body = "\n\n".join(" ".join(p) for p in paragraphs if p)
    return (body + "\n") if body else ""


def _wrap_two_lines(words: Sequence[str], max_line_chars: int) -> str:
    joined = " ".join(words)
    if len(joined) <= max_line_chars or len(words) < 2:
        return joined

    best_split = 1
    best_balance = float("inf")
    for idx in range(1, len(words)):
        left = " ".join(words[:idx])
        right = " ".join(words[idx:])
        overflow = max(0, len(left) - max_line_chars) + max(0, len(right) - max_line_chars)
        balance = abs(len(left) - len(right)) + overflow * 100
        if balance < best_balance:
            best_balance = balance
            best_split = idx

    return " ".join(words[:best_split]) + "\n" + " ".join(words[best_split:])


def build_cues(
    words: Sequence[Word],
    *,
    max_chars: int = 84,
    max_line_chars: int = 42,
    max_duration_ms: int = 6000,
    pause_split_ms: int = 800,
    min_cue_ms: int = 300,
    total_duration_ms: int | None = None,
) -> list[SubtitleCue]:
    """Group word timestamps into readable, monotonic, non-overlapping SRT cues."""
    clean_words = [w for w in words if w.text.strip()]
    if not clean_words:
        return []

    raw_groups: list[list[Word]] = []
    cur: list[Word] = []
    cur_len = 0

    for w in clean_words:
        tok = w.text.strip()
        if not cur:
            cur = [w]
            cur_len = len(tok)
            continue

        prev = cur[-1]
        gap = w.start_ms - prev.end_ms
        projected_len = cur_len + 1 + len(tok)
        projected_dur = w.end_ms - cur[0].start_ms

        should_split = (
            gap >= pause_split_ms
            or projected_len > max_chars
            or projected_dur > max_duration_ms
            or (_ends_sentence(prev.text) and (cur_len >= max_line_chars or gap >= 400))
        )
        if should_split:
            raw_groups.append(cur)
            cur = [w]
            cur_len = len(tok)
        else:
            cur.append(w)
            cur_len = projected_len

    if cur:
        raw_groups.append(cur)

    cues: list[SubtitleCue] = []
    for idx, grp in enumerate(raw_groups):
        start_ms = max(0, grp[0].start_ms)
        if cues and start_ms < cues[-1].end_ms:
            start_ms = cues[-1].end_ms
        end_ms = max(start_ms + min_cue_ms, grp[-1].end_ms)
        if idx + 1 < len(raw_groups):
            next_start = max(start_ms + 1, raw_groups[idx + 1][0].start_ms)
            if end_ms > next_start:
                end_ms = next_start
        if total_duration_ms is not None and end_ms > total_duration_ms and total_duration_ms > start_ms:
            end_ms = total_duration_ms
        if end_ms <= start_ms:
            end_ms = start_ms + 1

        text = _wrap_two_lines([w.text.strip() for w in grp], max_line_chars=max_line_chars)
        cues.append(SubtitleCue(index=idx + 1, start_ms=start_ms, end_ms=end_ms, text=text))

    return cues


def format_srt_timestamp(ms: int) -> str:
    """Format milliseconds as an SRT timestamp `HH:MM:SS,mmm`."""
    clamped = max(0, int(ms))
    hours, rem = divmod(clamped, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def format_srt(cues: Sequence[SubtitleCue]) -> str:
    """Render SubtitleCue sequence to SRT file text."""
    if not cues:
        return ""
    blocks = [
        f"{cue.index}\n{format_srt_timestamp(cue.start_ms)} --> {format_srt_timestamp(cue.end_ms)}\n{cue.text}"
        for cue in cues
    ]
    return "\n\n".join(blocks) + "\n"


def format_json(
    *,
    input_path: Path,
    model_path: Path,
    backend: str,
    duration_s: float,
    elapsed_s: float,
    text: str,
    cues: Sequence[SubtitleCue],
    words: Sequence[Word],
) -> str:
    """Render transcript, cues, words, and runtime metrics as formatted JSON."""
    speedup = (duration_s / elapsed_s) if elapsed_s > 0 else 0.0
    rtf = (elapsed_s / duration_s) if duration_s > 0 else 0.0
    payload = {
        "input": str(input_path),
        "model": str(model_path),
        "backend": backend,
        "duration_s": round(duration_s, 3),
        "elapsed_s": round(elapsed_s, 3),
        "rtf": round(rtf, 5),
        "speedup_x": round(speedup, 2),
        "text": text.strip(),
        "segments": [
            {
                "id": cue.index,
                "start_ms": cue.start_ms,
                "end_ms": cue.end_ms,
                "text": cue.text.replace("\n", " "),
            }
            for cue in cues
        ],
        "words": [
            {
                "text": w.text,
                "start_ms": w.start_ms,
                "end_ms": w.end_ms,
            }
            for w in words
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
