"""Unit tests for parakeet_batch.chunker."""

from __future__ import annotations

import array

from parakeet_batch.audio import SAMPLE_RATE, SilenceInterval
from parakeet_batch.chunker import find_quietest_sample, plan_chunks


def test_short_audio_returns_single_chunk() -> None:
    n = 15 * SAMPLE_RATE
    chunks = plan_chunks(n, [], target_chunk_s=30.0, overlap_s=2.0)
    assert len(chunks) == 1
    assert chunks[0].core_start == 0
    assert chunks[0].core_end == n
    assert chunks[0].audio_start == 0
    assert chunks[0].audio_end == n


def test_empty_audio_returns_no_chunks() -> None:
    assert plan_chunks(0, []) == []


def test_cuts_at_silence_midpoint_and_partitions_with_overlap() -> None:
    n = 100 * SAMPLE_RATE
    silences = [
        SilenceInterval(start_s=28.0, end_s=29.0),  # mid = 28.5s
        SilenceInterval(start_s=58.0, end_s=59.2),  # mid = 58.6s
        SilenceInterval(start_s=87.0, end_s=88.0),  # mid = 87.5s
    ]
    chunks = plan_chunks(n, silences, target_chunk_s=30.0, overlap_s=2.0)
    assert len(chunks) >= 3

    # Core spans must exactly partition [0, n) without gaps or overlaps
    assert chunks[0].core_start == 0
    assert chunks[-1].core_end == n
    for idx in range(1, len(chunks)):
        assert chunks[idx].core_start == chunks[idx - 1].core_end

    # First boundary should snap to 28.5s silence midpoint
    assert abs(chunks[0].core_end - int(28.5 * SAMPLE_RATE)) <= 1
    # Overlap of 1s each side around internal cuts
    assert chunks[0].audio_start == 0
    assert chunks[0].audio_end == chunks[0].core_end + SAMPLE_RATE
    assert chunks[1].audio_start == chunks[1].core_start - SAMPLE_RATE
    assert chunks[-1].audio_end == n


def test_energy_fallback_finds_quiet_valley_when_no_silences() -> None:
    # 70s audio at 16 kHz: loud everywhere EXCEPT a quiet pocket around 29.0s
    n = 70 * SAMPLE_RATE
    samples = array.array("f", [0.5] * n)
    q0 = int(28.6 * SAMPLE_RATE)
    q1 = int(29.4 * SAMPLE_RATE)
    for i in range(q0, q1):
        samples[i] = 0.001

    cut = find_quietest_sample(
        samples,
        win_start=20 * SAMPLE_RATE,
        win_end=34 * SAMPLE_RATE,
        target=30 * SAMPLE_RATE,
    )
    assert q0 <= cut <= q1

    chunks = plan_chunks(n, [], pcm_f32=samples, target_chunk_s=30.0, overlap_s=2.0)
    assert len(chunks) >= 2
    assert q0 <= chunks[0].core_end <= q1
