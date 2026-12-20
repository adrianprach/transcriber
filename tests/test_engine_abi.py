"""ABI size check: bindings must accept same-or-older libtranscribe structs, refuse newer ones."""

from __future__ import annotations

import ctypes

import pytest

from parakeet_batch import engine


class _Fn:
    """Stand-in for a ctypes function: accepts restype/argtypes and returns a fixed value."""

    def __init__(self, result=0):
        self.result = result

    def __call__(self, *args):
        return self.result(*args) if callable(self.result) else self.result


class _FakeLib:
    def __init__(self, sizes: dict[int, int]):
        self._sizes = sizes
        self.transcribe_abi_struct_size = _Fn(lambda abi_id: sizes[abi_id])

    def __getattr__(self, name: str) -> _Fn:
        fn = _Fn()
        setattr(self, name, fn)
        return fn


def _python_sizes(delta_run_params: int = 0) -> dict[int, int]:
    sizes = {
        engine.TRANSCRIBE_ABI_MODEL_LOAD_PARAMS: ctypes.sizeof(engine._ModelLoadParams),
        engine.TRANSCRIBE_ABI_SESSION_PARAMS: ctypes.sizeof(engine._SessionParams),
        engine.TRANSCRIBE_ABI_RUN_PARAMS: ctypes.sizeof(engine._RunParams) + delta_run_params,
        engine.TRANSCRIBE_ABI_SEGMENT: ctypes.sizeof(engine._Segment),
        engine.TRANSCRIBE_ABI_WORD: ctypes.sizeof(engine._Word),
        engine.TRANSCRIBE_ABI_EXT: ctypes.sizeof(engine._TranscribeExt),
    }
    return sizes


def test_run_params_matches_transcribe_cpp_0_6_layout() -> None:
    # transcribe.cpp 0.6.0 reports sizeof(transcribe_run_params) == 112 on 64-bit platforms.
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(engine._RunParams) == 112


def test_same_size_library_is_accepted() -> None:
    engine._configure_and_verify_lib(_FakeLib(_python_sizes()))


def test_older_library_with_smaller_struct_is_accepted() -> None:
    # e.g. a 0.5.x library whose run params end before `transcript_style`.
    engine._configure_and_verify_lib(_FakeLib(_python_sizes(delta_run_params=-8)))


def test_newer_library_with_larger_struct_is_refused() -> None:
    with pytest.raises(RuntimeError, match="newer than these bindings"):
        engine._configure_and_verify_lib(_FakeLib(_python_sizes(delta_run_params=8)))
