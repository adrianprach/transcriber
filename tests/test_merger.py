"""Unit tests for parakeet_batch.merger."""

from __future__ import annotations

from parakeet_batch.audio import SAMPLE_RATE
from parakeet_batch.chunker import AudioChunk
from parakeet_batch.merger import merge_chunk_words, merge_two_word_lists
from parakeet_batch.types import Word


def test_merge_overlap_with_exact_and_punctuated_boundary() -> None:
    prev_words = [
        Word("We", 1000, 1200),
        Word("need", 1250, 1450),
        Word("to", 1500, 1650),
        Word("verify", 1700, 2000),
        Word("every", 2050, 2300),
        Word("single", 2350, 2650),
        Word("boundary.", 2700, 3100),  # near cut edge
    ]
    curr_words = [
        Word("verify", 1710, 2010),
        Word("every", 2060, 2310),
        Word("single", 2360, 2660),
        Word("boundary", 2710, 3090),
        Word("carefully", 3120, 3550),
        Word("today.", 3600, 3950),
    ]
    merged = merge_two_word_lists(
        prev_words,
        curr_words,
        cut_ms=2500,
        ov_start_ms=1500,
        ov_end_ms=3500,
    )
    assert [w.text for w in merged] == [
        "We",
        "need",
        "to",
        "verify",
        "every",
        "single",
        "boundary",
        "carefully",
        "today.",
    ]


def test_merge_preserves_legitimate_repeated_words_inside_chunk() -> None:
    # Real repeated phrase ("that that" and "had had") away from cut boundary must not collapse
    prev_words = [
        Word("I", 200, 350),
        Word("know", 400, 600),
        Word("that", 650, 800),
        Word("that", 900, 1100),
        Word("worked", 1150, 1450),
        Word("before", 2100, 2450),
    ]
    curr_words = [
        Word("worked", 1160, 1460),
        Word("before", 2110, 2460),
        Word("we", 2500, 2700),
        Word("had", 2800, 3000),
        Word("had", 3100, 3300),
        Word("lunch.", 3350, 3700),
    ]
    merged = merge_two_word_lists(
        prev_words,
        curr_words,
        cut_ms=2250,
        ov_start_ms=1250,
        ov_end_ms=3250,
    )
    assert [w.text for w in merged] == [
        "I",
        "know",
        "that",
        "that",
        "worked",
        "before",
        "we",
        "had",
        "had",
        "lunch.",
    ]


def test_merge_clean_pause_without_shared_overlap_words() -> None:
    prev_words = [Word("Hello", 500, 900), Word("world.", 950, 1300)]
    curr_words = [Word("Next", 2800, 3100), Word("topic.", 3150, 3500)]
    merged = merge_two_word_lists(
        prev_words,
        curr_words,
        cut_ms=2000,
        ov_start_ms=1000,
        ov_end_ms=3000,
    )
    assert [w.text for w in merged] == ["Hello", "world.", "Next", "topic."]


def test_merge_chunk_words_shifts_local_timestamps() -> None:
    chunks = [
        AudioChunk(index=0, core_start=0, core_end=10 * SAMPLE_RATE, audio_start=0, audio_end=11 * SAMPLE_RATE),
        AudioChunk(
            index=1,
            core_start=10 * SAMPLE_RATE,
            core_end=20 * SAMPLE_RATE,
            audio_start=9 * SAMPLE_RATE,
            audio_end=20 * SAMPLE_RATE,
        ),
    ]
    c0_words = [Word("Alpha", 500, 900), Word("bridge", 9800, 10200)]
    c1_words = [Word("bridge", 800, 1200), Word("omega.", 2500, 3000)]

    merged = merge_chunk_words(chunks, [c0_words, c1_words])
    assert [(w.text, w.start_ms, w.end_ms) for w in merged] == [
        ("Alpha", 500, 900),
        ("bridge", 9800, 10200),
        ("omega.", 11500, 12000),
    ]


def test_merge_single_edge_clipped_word_with_stretched_duration() -> None:
    # Regression: a word right before a silence cut whose start in chunk N+1 aligns
    # near ov_start_ms while its end_ms is stretched into silence must still deduplicate.
    prev_words = [
        Word("repeating", 69468, 69628),
        Word("phrases", 69948, 70028),
    ]
    curr_words = [
        Word("phrases.", 70245, 71605),
        Word("Section", 71685, 71845),
    ]
    merged = merge_two_word_lists(
        prev_words,
        curr_words,
        cut_ms=70800,
        ov_start_ms=69800,
        ov_end_ms=71800,
    )
    assert [(w.text, w.start_ms, w.end_ms) for w in merged] == [
        ("repeating", 69468, 69628),
        ("phrases.", 69948, 70028),
        ("Section", 71685, 71845),
    ]
