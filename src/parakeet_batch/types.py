"""Shared dataclasses for parakeet-batch."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Word:
    """A single recognized word with global timestamps in milliseconds."""

    text: str
    start_ms: int
    end_ms: int

    @property
    def mid_ms(self) -> int:
        return (self.start_ms + self.end_ms) // 2


@dataclass(frozen=True)
class TranscriptionChunkResult:
    """Result from running inference on a single PCM chunk."""

    text: str
    words: list[Word]
    status: int = 0
