"""Silence-aware audio chunk planning with overlap for long-form transcription."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from .audio import SAMPLE_RATE, SilenceInterval


@dataclass(frozen=True)
class AudioChunk:
    """A single chunk span in 16 kHz sample coordinates.

    `core_start..core_end` partitions `[0, n_samples)` cleanly without gaps or
    overlap. `audio_start..audio_end` widens the slice by `overlap_s / 2` on
    boundaries shared with adjacent chunks so boundary words get full context.
    """

    index: int
    core_start: int
    core_end: int
    audio_start: int
    audio_end: int
    sample_rate: int = SAMPLE_RATE

    @property
    def n_samples(self) -> int:
        return max(0, self.audio_end - self.audio_start)

    @property
    def core_start_ms(self) -> int:
        return round(self.core_start * 1000.0 / self.sample_rate)

    @property
    def core_end_ms(self) -> int:
        return round(self.core_end * 1000.0 / self.sample_rate)

    @property
    def audio_start_ms(self) -> int:
        return round(self.audio_start * 1000.0 / self.sample_rate)

    @property
    def audio_end_ms(self) -> int:
        return round(self.audio_end * 1000.0 / self.sample_rate)


def find_quietest_sample(
    pcm_f32: Sequence[float],
    win_start: int,
    win_end: int,
    target: int,
    *,
    sample_rate: int = SAMPLE_RATE,
    rms_win_ms: int = 200,
    step_ms: int = 50,
    stride: int = 8,
) -> int:
    """Locate the lowest-energy cut point inside [win_start, win_end].

    Uses strided float32 sampling over sliding RMS windows (~0.3 ms per search in
    pure Python) with a mild proximity tie-breaker toward `target`.
    """
    n = len(pcm_f32)
    win_start = max(0, win_start)
    win_end = min(n, win_end)
    if win_end <= win_start:
        return max(0, min(n, target))

    half_win = max(1, int(round(rms_win_ms * 0.5 * sample_rate / 1000.0)))
    step = max(1, int(round(step_ms * sample_rate / 1000.0)))
    half_span = max(1.0, (win_end - win_start) * 0.5)

    best_pos = max(win_start, min(win_end, target))
    best_score = float("inf")

    pos = win_start
    while pos <= win_end:
        s0 = max(0, pos - half_win)
        s1 = min(n, pos + half_win)
        if s1 > s0:
            sq_sum = 0.0
            count = 0
            for idx in range(s0, s1, stride):
                val = pcm_f32[idx]
                sq_sum += val * val
                count += 1
            rms = math.sqrt(sq_sum / count) if count else 0.0
            dist_penalty = 1.0 + 0.05 * (abs(pos - target) / half_span)
            score = rms * dist_penalty
            if score < best_score:
                best_score = score
                best_pos = pos
        pos += step

    return best_pos


def _pick_silence_cut(
    silences: Sequence[SilenceInterval],
    win_start: int,
    win_end: int,
    target: int,
    sample_rate: int,
    min_clipped_s: float = 0.25,
) -> int | None:
    """Choose the best cut point inside a silence interval overlapping [win_start, win_end]."""
    win_start_s = win_start / float(sample_rate)
    win_end_s = win_end / float(sample_rate)
    target_s = target / float(sample_rate)
    span_s = max(1e-6, win_end_s - win_start_s)

    best_cut_s: float | None = None
    best_rank = (-1.0, -float("inf"))

    for iv in silences:
        c0 = max(iv.start_s, win_start_s)
        c1 = min(iv.end_s, win_end_s)
        clipped_dur = c1 - c0
        if clipped_dur <= 0.0:
            continue
        if clipped_dur < min_clipped_s and iv.duration_s < min_clipped_s:
            continue
        mid_s = (c0 + c1) * 0.5
        # Prefer clearly audible pauses (>= 0.35s) close to target, or longest pause.
        dur_bucket = round(min(clipped_dur, 1.5), 1)
        proximity = -abs(mid_s - target_s) / span_s
        rank = (dur_bucket, proximity)
        if rank > best_rank:
            best_rank = rank
            best_cut_s = mid_s

    if best_cut_s is None:
        return None
    cut_sample = int(round(best_cut_s * sample_rate))
    return max(win_start, min(win_end, cut_sample))


def plan_chunks(
    n_samples: int,
    silences: Sequence[SilenceInterval],
    *,
    pcm_f32: Sequence[float] | None = None,
    sample_rate: int = SAMPLE_RATE,
    target_chunk_s: float = 30.0,
    min_chunk_s: float | None = None,
    max_chunk_s: float | None = None,
    overlap_s: float = 2.0,
    min_tail_s: float = 4.0,
) -> list[AudioChunk]:
    """Partition `n_samples` into silence-aligned chunks with symmetric overlap."""
    if n_samples <= 0:
        return []
    if target_chunk_s <= 0:
        raise ValueError("target_chunk_s must be positive")
    if overlap_s < 0:
        raise ValueError("overlap_s must be non-negative")

    if min_chunk_s is None:
        min_chunk_s = max(5.0, target_chunk_s * 0.65)
    if max_chunk_s is None:
        max_chunk_s = target_chunk_s * 1.15
    if min_chunk_s > target_chunk_s:
        min_chunk_s = target_chunk_s
    if max_chunk_s < target_chunk_s:
        max_chunk_s = target_chunk_s

    target_samples = max(1, int(round(target_chunk_s * sample_rate)))
    min_samples = max(1, int(round(min_chunk_s * sample_rate)))
    max_samples = max(min_samples + 1, int(round(max_chunk_s * sample_rate)))
    min_tail_samples = max(1, int(round(min_tail_s * sample_rate)))
    half_ov = int(round((overlap_s * 0.5) * sample_rate))

    if n_samples <= max_samples:
        return [
            AudioChunk(
                index=0,
                core_start=0,
                core_end=n_samples,
                audio_start=0,
                audio_end=n_samples,
                sample_rate=sample_rate,
            )
        ]

    core_spans: list[tuple[int, int]] = []
    pos = 0
    while n_samples - pos > max_samples:
        remaining = n_samples - pos
        win_start = pos + min_samples
        win_end = min(n_samples - min_tail_samples, pos + max_samples)
        if win_end <= win_start:
            # Remaining audio is too close to the end to leave a full min_tail;
            # split cleanly in half so neither side is tiny.
            cut = pos + remaining // 2
        else:
            target = max(win_start, min(win_end, pos + target_samples))
            cut = _pick_silence_cut(silences, win_start, win_end, target, sample_rate)
            if cut is None:
                if pcm_f32 is not None:
                    cut = find_quietest_sample(
                        pcm_f32, win_start, win_end, target, sample_rate=sample_rate
                    )
                else:
                    cut = target

        cut = max(pos + 1, min(n_samples - 1, cut))
        core_spans.append((pos, cut))
        pos = cut

    if pos < n_samples:
        if core_spans and (n_samples - pos) < min_tail_samples:
            prev_start, _ = core_spans[-1]
            if (n_samples - prev_start) <= max_samples + min_tail_samples:
                core_spans[-1] = (prev_start, n_samples)
            else:
                core_spans.append((pos, n_samples))
        else:
            core_spans.append((pos, n_samples))

    chunks: list[AudioChunk] = []
    last_idx = len(core_spans) - 1
    for idx, (c_start, c_end) in enumerate(core_spans):
        a_start = max(0, c_start - half_ov) if idx > 0 else 0
        a_end = min(n_samples, c_end + half_ov) if idx < last_idx else n_samples
        chunks.append(
            AudioChunk(
                index=idx,
                core_start=c_start,
                core_end=c_end,
                audio_start=a_start,
                audio_end=a_end,
                sample_rate=sample_rate,
            )
        )
    return chunks
