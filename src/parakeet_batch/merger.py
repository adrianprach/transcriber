"""Overlap alignment and word-level merging across chunk boundaries."""

from __future__ import annotations

import re
from typing import Sequence

from .chunker import AudioChunk
from .types import Word

_PUNCT_EDGE_RE = re.compile(r"^[^\w']+|[^\w']+$")


def normalize_word(text: str) -> str:
    """Normalize a word token for overlap matching (lowercase, strip edge punctuation)."""
    return _PUNCT_EDGE_RE.sub("", text.strip().lower())


def _levenshtein_le1(a: str, b: str) -> bool:
    """Return True if edit distance between `a` and `b` is <= 1."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        diffs = sum(1 for x, y in zip(a, b) if x != y)
        return diffs <= 1
    if la > lb:
        a, b = b, a
        la, lb = lb, la
    # la + 1 == lb
    i = j = 0
    skipped = False
    while i < la and j < lb:
        if a[i] == b[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


_SENTENCE_PUNCT = (".", "?", "!")


def _time_proximity_ms(w_a: Word, w_b: Word) -> int:
    """Closest alignment distance between two word intervals (handles edge-stretched tokens)."""
    return min(abs(w_a.mid_ms - w_b.mid_ms), abs(w_a.start_ms - w_b.start_ms))


def _pair_score(w_a: Word, norm_a: str, w_b: Word, norm_b: str, max_time_diff_ms: int) -> float:
    if not norm_a or not norm_b:
        return -2.0
    dt = _time_proximity_ms(w_a, w_b)
    if norm_a == norm_b and dt <= max_time_diff_ms:
        return 3.0
    if len(norm_a) >= 4 and len(norm_b) >= 4 and dt <= 600 and _levenshtein_le1(norm_a, norm_b):
        return 1.5
    return -2.0


def _local_align_anchors(
    prev_tail: Sequence[Word],
    curr_head: Sequence[Word],
    *,
    max_time_diff_ms: int,
) -> list[tuple[int, int]]:
    """Run Smith-Waterman local alignment to find matched anchor index pairs."""
    m = len(prev_tail)
    n = len(curr_head)
    if m == 0 or n == 0:
        return []

    norm_a = [normalize_word(w.text) for w in prev_tail]
    norm_b = [normalize_word(w.text) for w in curr_head]
    gap = -1.0

    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    bt = [[0] * (n + 1) for _ in range(m + 1)]  # 0=stop, 1=diag, 2=up, 3=left

    best_score = 0.0
    best_pos = (0, 0)

    for i in range(1, m + 1):
        wi = prev_tail[i - 1]
        ni = norm_a[i - 1]
        for j in range(1, n + 1):
            diag = dp[i - 1][j - 1] + _pair_score(wi, ni, curr_head[j - 1], norm_b[j - 1], max_time_diff_ms)
            up = dp[i - 1][j] + gap
            left = dp[i][j - 1] + gap
            best = 0.0
            move = 0
            if diag > best:
                best = diag
                move = 1
            if up > best:
                best = up
                move = 2
            if left > best:
                best = left
                move = 3
            dp[i][j] = best
            bt[i][j] = move
            if best > best_score:
                best_score = best
                best_pos = (i, j)

    if best_score <= 0.0:
        return []

    anchors: list[tuple[int, int]] = []
    i, j = best_pos
    while i > 0 and j > 0 and bt[i][j] != 0:
        move = bt[i][j]
        if move == 1:
            sc = _pair_score(prev_tail[i - 1], norm_a[i - 1], curr_head[j - 1], norm_b[j - 1], max_time_diff_ms)
            if sc > 0.0:
                anchors.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif move == 2:
            i -= 1
        else:
            j -= 1

    anchors.reverse()
    if len(anchors) == 1:
        ia, ja = anchors[0]
        if _time_proximity_ms(prev_tail[ia], curr_head[ja]) > 900:
            return []
    return anchors


def merge_two_word_lists(
    prev_words: Sequence[Word],
    curr_words: Sequence[Word],
    *,
    cut_ms: int,
    ov_start_ms: int,
    ov_end_ms: int,
    margin_ms: int = 500,
    max_time_diff_ms: int = 1500,
) -> list[Word]:
    """Merge `prev_words` and `curr_words` across an overlap region around `cut_ms`."""
    if not prev_words:
        return list(curr_words)
    if not curr_words:
        return list(prev_words)

    # Identify tail of prev and head of curr near the overlap window.
    p_start = len(prev_words)
    for idx, w in enumerate(prev_words):
        if w.end_ms >= ov_start_ms - margin_ms:
            p_start = idx
            break

    c_end = 0
    for idx, w in enumerate(curr_words):
        if w.start_ms <= ov_end_ms + margin_ms:
            c_end = idx + 1
        else:
            break

    prev_tail = prev_words[p_start:]
    curr_head = curr_words[:c_end]

    anchors = _local_align_anchors(prev_tail, curr_head, max_time_diff_ms=max_time_diff_ms)

    if anchors:
        best_pair = min(
            anchors,
            key=lambda pair: abs(((prev_tail[pair[0]].mid_ms + curr_head[pair[1]].mid_ms) * 0.5) - cut_ms),
        )
        i_best, j_best = best_pair
        p_idx = p_start + i_best
        pw = prev_words[p_idx]
        cw = curr_words[j_best]
        anchor_mid = (pw.mid_ms + cw.mid_ms) * 0.5
        chosen = pw if anchor_mid <= cut_ms else cw
        if chosen is pw and not pw.text.endswith(_SENTENCE_PUNCT) and cw.text.endswith(_SENTENCE_PUNCT):
            chosen = Word(text=pw.text + cw.text[-1], start_ms=pw.start_ms, end_ms=pw.end_ms)
        prefix = list(prev_words[:p_idx]) + [chosen]
        suffix = list(curr_words[j_best + 1 :])
    else:
        prefix = [w for w in prev_words if w.mid_ms <= cut_ms]
        suffix = [w for w in curr_words if w.mid_ms > cut_ms]

    # Guard against a duplicated word straddling the overlap window when fallback split ran.
    while prefix and suffix:
        last_p = prefix[-1]
        first_s = suffix[0]
        norm_p = normalize_word(last_p.text)
        norm_s = normalize_word(first_s.text)
        in_overlap = (
            last_p.end_ms >= ov_start_ms - margin_ms
            and first_s.start_ms <= ov_end_ms + margin_ms
        )
        close_in_time = (first_s.start_ms - last_p.end_ms) < 400
        if norm_p and norm_p == norm_s and in_overlap and close_in_time:
            if not last_p.text.endswith(_SENTENCE_PUNCT) and first_s.text.endswith(_SENTENCE_PUNCT):
                prefix[-1] = Word(
                    text=last_p.text + first_s.text[-1],
                    start_ms=last_p.start_ms,
                    end_ms=last_p.end_ms,
                )
            suffix.pop(0)
        else:
            break

    return prefix + suffix


def shift_chunk_words(chunk: AudioChunk, local_words: Sequence[Word]) -> list[Word]:
    """Shift chunk-local word timestamps into the global audio timeline."""
    offset = chunk.audio_start_ms
    max_ms = chunk.audio_end_ms
    shifted: list[Word] = []
    for w in local_words:
        s_ms = max(offset, min(max_ms, offset + w.start_ms))
        e_ms = max(s_ms, min(max_ms, offset + w.end_ms))
        shifted.append(Word(text=w.text, start_ms=s_ms, end_ms=e_ms))
    return shifted


def merge_chunk_words(
    chunks: Sequence[AudioChunk],
    chunk_word_lists: Sequence[Sequence[Word]],
) -> list[Word]:
    """Shift and sequentially merge words across all chunks into one global word list."""
    if len(chunks) != len(chunk_word_lists):
        raise ValueError(
            f"chunks length ({len(chunks)}) != chunk_word_lists length ({len(chunk_word_lists)})"
        )
    if not chunks:
        return []

    merged = shift_chunk_words(chunks[0], chunk_word_lists[0])
    for idx in range(1, len(chunks)):
        prev_chunk = chunks[idx - 1]
        curr_chunk = chunks[idx]
        curr_global = shift_chunk_words(curr_chunk, chunk_word_lists[idx])
        merged = merge_two_word_lists(
            merged,
            curr_global,
            cut_ms=curr_chunk.core_start_ms,
            ov_start_ms=curr_chunk.audio_start_ms,
            ov_end_ms=prev_chunk.audio_end_ms,
        )
    return merged
