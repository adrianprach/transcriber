"""Integration test loading libtranscribe and any locally available ASR GGUF model."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from parakeet_batch.audio import decode_audio_to_pcm, open_pcm_view
from parakeet_batch.config import get_saved_model
from parakeet_batch.engine import TranscribeEngine, find_library
from parakeet_batch.models import discover_gguf_models

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_JFK = REPO_ROOT / "transcribe.cpp" / "samples" / "jfk.wav"


def _find_test_model() -> Path | None:
    env_model = os.environ.get("PARAKEET_TEST_MODEL", "").strip()
    if env_model:
        candidate = Path(env_model).expanduser()
        if candidate.is_file():
            return candidate
    saved = get_saved_model()
    if saved is not None:
        return saved
    for info in discover_gguf_models(use_mdfind=True):
        if info.is_asr:
            return info.path
    return None


TEST_MODEL = _find_test_model()


@pytest.mark.skipif(
    TEST_MODEL is None or not SAMPLE_JFK.is_file(),
    reason="No local ASR GGUF model or transcribe.cpp/samples/jfk.wav found",
)
def test_real_gguf_jfk_smoke(tmp_path: Path) -> None:
    assert TEST_MODEL is not None
    lib_path = find_library()
    assert lib_path.is_file()

    dec = decode_audio_to_pcm(SAMPLE_JFK, tmp_path / "jfk.f32")
    assert dec.n_samples == 176_000

    with open_pcm_view(dec.pcm_path) as pcm, TranscribeEngine(TEST_MODEL, backend="auto") as eng:
        assert eng.arch
        assert eng.backend_name

        res = eng.transcribe_pcm(pcm)
        assert "americans" in res.text.lower()
        assert "country" in res.text.lower()
        assert len(res.words) >= 20
        assert res.words[0].start_ms >= 0
        assert res.words[-1].end_ms <= 12000

        batch_res = eng.transcribe_pcm_batch([pcm[:80_000], pcm[80_000:]])
        assert len(batch_res) == 2
        assert "americans" in batch_res[0].text.lower()
        assert "country" in batch_res[1].text.lower()
