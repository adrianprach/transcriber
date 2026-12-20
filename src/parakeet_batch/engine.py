"""Pure-stdlib ctypes bindings for libtranscribe (transcribe.cpp)."""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .types import TranscriptionChunkResult, Word

ENV_LIB_PATH = "PARAKEET_BATCH_LIB"
ENV_TRANSCRIBE_LIBRARY = "TRANSCRIBE_LIBRARY"

# Status codes (include/transcribe.h)
TRANSCRIBE_OK = 0
TRANSCRIBE_ERR_OUTPUT_TRUNCATED = 18
TRANSCRIBE_ERR_OUTPUT_REPETITION = 19

# Log levels
TRANSCRIBE_LOG_LEVEL_NONE = 0
TRANSCRIBE_LOG_LEVEL_INFO = 1
TRANSCRIBE_LOG_LEVEL_WARN = 2
TRANSCRIBE_LOG_LEVEL_ERROR = 3
TRANSCRIBE_LOG_LEVEL_DEBUG = 4
TRANSCRIBE_LOG_LEVEL_CONT = 5

# ABI struct IDs (transcribe_abi_struct)
TRANSCRIBE_ABI_MODEL_LOAD_PARAMS = 0
TRANSCRIBE_ABI_SESSION_PARAMS = 1
TRANSCRIBE_ABI_RUN_PARAMS = 2
TRANSCRIBE_ABI_SEGMENT = 6
TRANSCRIBE_ABI_WORD = 7
TRANSCRIBE_ABI_EXT = 12

# Task & timestamp enums
TRANSCRIBE_TASK_TRANSCRIBE = 0
TRANSCRIBE_TIMESTAMPS_NONE = 0
TRANSCRIBE_TIMESTAMPS_AUTO = 1
TRANSCRIBE_TIMESTAMPS_SEGMENT = 2
TRANSCRIBE_TIMESTAMPS_WORD = 3
TRANSCRIBE_TIMESTAMPS_TOKEN = 4

_TIMESTAMP_MODES: dict[str, int] = {
    "none": TRANSCRIBE_TIMESTAMPS_NONE,
    "auto": TRANSCRIBE_TIMESTAMPS_AUTO,
    "segment": TRANSCRIBE_TIMESTAMPS_SEGMENT,
    "word": TRANSCRIBE_TIMESTAMPS_WORD,
    "token": TRANSCRIBE_TIMESTAMPS_TOKEN,
}

# KV / mode defaults
TRANSCRIBE_KV_TYPE_AUTO = 0
TRANSCRIBE_PNC_MODE_DEFAULT = 0
TRANSCRIBE_ITN_MODE_DEFAULT = 0
TRANSCRIBE_DIARIZE_MODE_DEFAULT = 0

# Backends
_BACKENDS: dict[str, int] = {
    "auto": 0,
    "cpu": 1,
    "metal": 2,
    "vulkan": 3,
    "cpu_accel": 4,
    "cuda": 5,
    "rocm": 6,
}


class _TranscribeExt(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint64), ("kind", ctypes.c_uint32)]


class _ModelLoadParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("backend", ctypes.c_int),
        ("device", ctypes.c_void_p),
        ("no_mmap", ctypes.c_bool),
    ]


class _SessionParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("n_threads", ctypes.c_int),
        ("kv_type", ctypes.c_int),
        ("n_ctx", ctypes.c_int32),
    ]


class _RunParams(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("task", ctypes.c_int),
        ("timestamps", ctypes.c_int),
        ("pnc", ctypes.c_int),
        ("itn", ctypes.c_int),
        ("diarize", ctypes.c_int),
        ("language", ctypes.c_char_p),
        ("target_language", ctypes.c_char_p),
        ("keep_special_tags", ctypes.c_bool),
        ("family", ctypes.POINTER(_TranscribeExt)),
        ("spec_k_drafts", ctypes.c_int32),
        ("vocabulary", ctypes.POINTER(ctypes.c_char_p)),
        ("n_vocabulary", ctypes.c_int32),
        ("prompt", ctypes.c_char_p),
        ("prefix", ctypes.c_char_p),
        # Appended in transcribe.cpp 0.6.0. Older libraries (smaller struct) never touch it and the
        # zero default means TRANSCRIBE_TRANSCRIPT_STYLE_DEFAULT, so both versions work.
        ("transcript_style", ctypes.c_int),
    ]


class _Segment(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("t0_ms", ctypes.c_int64),
        ("t1_ms", ctypes.c_int64),
        ("first_word", ctypes.c_int),
        ("n_words", ctypes.c_int),
        ("first_token", ctypes.c_int),
        ("n_tokens", ctypes.c_int),
        ("text", ctypes.c_char_p),
        ("speaker_id", ctypes.c_int32),
    ]


class _Word(ctypes.Structure):
    _fields_ = [
        ("struct_size", ctypes.c_uint64),
        ("t0_ms", ctypes.c_int64),
        ("t1_ms", ctypes.c_int64),
        ("seg_index", ctypes.c_int),
        ("first_token", ctypes.c_int),
        ("n_tokens", ctypes.c_int),
        ("text", ctypes.c_char_p),
    ]


_LOG_CB_TYPE = ctypes.CFUNCTYPE(None, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p)
_PINNED_LOG_CB = None
_LOG_VERBOSE = False
_LOADED_LIBS: dict[Path, ctypes.CDLL] = {}


def _default_lib_name() -> str:
    if sys.platform == "darwin":
        return "libtranscribe.dylib"
    if sys.platform == "win32":
        return "transcribe.dll"
    return "libtranscribe.so"


def find_library(override: Path | None = None) -> Path:
    """Locate libtranscribe shared library across override, env vars, bundled _native, or build tree."""
    lib_name = _default_lib_name()
    candidates: list[Path] = []
    if override is not None:
        p = Path(override).expanduser().resolve()
        if not p.is_file():
            raise FileNotFoundError(f"Specified library does not exist: {p}")
        return p

    for env_key in (ENV_LIB_PATH, ENV_TRANSCRIBE_LIBRARY):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            candidates.append(Path(env_val).expanduser())

    pkg_dir = Path(__file__).resolve().parent
    candidates.append(pkg_dir / "_native" / lib_name)
    candidates.append(pkg_dir.parent.parent / "transcribe.cpp" / "build" / "src" / lib_name)

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()

    searched = "\n  - ".join(str(c) for c in candidates)
    raise FileNotFoundError(
        f"Could not find {lib_name}. Searched:\n  - {searched}\n"
        "Run `parakeet-batch fetch-engine` (or `./setup.sh` / `.\\setup.ps1`) to download the prebuilt engine,\n"
        "or `./scripts/build_engine.sh` to compile transcribe.cpp from source."
    )


def _log_trampoline(level: int, msg_bytes: bytes | None, _userdata: ctypes.c_void_p) -> None:
    if level == TRANSCRIBE_LOG_LEVEL_NONE:
        return
    if not _LOG_VERBOSE and level != TRANSCRIBE_LOG_LEVEL_ERROR:
        return
    msg = (msg_bytes or b"").decode("utf-8", errors="replace").rstrip("\n")
    if not msg:
        return
    prefix = {
        TRANSCRIBE_LOG_LEVEL_INFO: "[info]",
        TRANSCRIBE_LOG_LEVEL_WARN: "[warn]",
        TRANSCRIBE_LOG_LEVEL_ERROR: "[error]",
        TRANSCRIBE_LOG_LEVEL_DEBUG: "[debug]",
        TRANSCRIBE_LOG_LEVEL_CONT: "",
    }.get(level, "[log]")
    line = f"{prefix} {msg}".strip() if prefix else msg
    print(line, file=sys.stderr)


def _configure_and_verify_lib(lib: ctypes.CDLL) -> None:
    lib.transcribe_abi_struct_size.restype = ctypes.c_size_t
    lib.transcribe_abi_struct_size.argtypes = [ctypes.c_int]

    lib.transcribe_status_string.restype = ctypes.c_char_p
    lib.transcribe_status_string.argtypes = [ctypes.c_int]

    lib.transcribe_log_set.restype = None
    lib.transcribe_log_set.argtypes = [_LOG_CB_TYPE, ctypes.c_void_p]

    lib.transcribe_init_backends_default.restype = ctypes.c_int
    lib.transcribe_init_backends_default.argtypes = []

    lib.transcribe_model_load_params_init.restype = None
    lib.transcribe_model_load_params_init.argtypes = [ctypes.POINTER(_ModelLoadParams)]
    lib.transcribe_model_load_file.restype = ctypes.c_int
    lib.transcribe_model_load_file.argtypes = [
        ctypes.c_char_p,
        ctypes.POINTER(_ModelLoadParams),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.transcribe_model_free.restype = None
    lib.transcribe_model_free.argtypes = [ctypes.c_void_p]

    lib.transcribe_model_backend.restype = ctypes.c_char_p
    lib.transcribe_model_backend.argtypes = [ctypes.c_void_p]
    lib.transcribe_model_arch_string.restype = ctypes.c_char_p
    lib.transcribe_model_arch_string.argtypes = [ctypes.c_void_p]
    lib.transcribe_model_variant_string.restype = ctypes.c_char_p
    lib.transcribe_model_variant_string.argtypes = [ctypes.c_void_p]

    lib.transcribe_session_params_init.restype = None
    lib.transcribe_session_params_init.argtypes = [ctypes.POINTER(_SessionParams)]
    lib.transcribe_session_init.restype = ctypes.c_int
    lib.transcribe_session_init.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_SessionParams),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    lib.transcribe_session_free.restype = None
    lib.transcribe_session_free.argtypes = [ctypes.c_void_p]

    lib.transcribe_run_params_init.restype = None
    lib.transcribe_run_params_init.argtypes = [ctypes.POINTER(_RunParams)]
    lib.transcribe_run.restype = ctypes.c_int
    lib.transcribe_run.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_int,
        ctypes.POINTER(_RunParams),
    ]
    lib.transcribe_run_batch.restype = ctypes.c_int
    lib.transcribe_run_batch.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_float)),
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_int,
        ctypes.POINTER(_RunParams),
    ]

    lib.transcribe_full_text.restype = ctypes.c_char_p
    lib.transcribe_full_text.argtypes = [ctypes.c_void_p]
    lib.transcribe_n_segments.restype = ctypes.c_int
    lib.transcribe_n_segments.argtypes = [ctypes.c_void_p]
    lib.transcribe_segment_init.restype = None
    lib.transcribe_segment_init.argtypes = [ctypes.POINTER(_Segment)]
    lib.transcribe_get_segment.restype = ctypes.c_int
    lib.transcribe_get_segment.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_Segment)]
    lib.transcribe_n_words.restype = ctypes.c_int
    lib.transcribe_n_words.argtypes = [ctypes.c_void_p]
    lib.transcribe_word_init.restype = None
    lib.transcribe_word_init.argtypes = [ctypes.POINTER(_Word)]
    lib.transcribe_get_word.restype = ctypes.c_int
    lib.transcribe_get_word.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_Word)]

    lib.transcribe_batch_n_results.restype = ctypes.c_int
    lib.transcribe_batch_n_results.argtypes = [ctypes.c_void_p]
    lib.transcribe_batch_status.restype = ctypes.c_int
    lib.transcribe_batch_status.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.transcribe_batch_full_text.restype = ctypes.c_char_p
    lib.transcribe_batch_full_text.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.transcribe_batch_n_segments.restype = ctypes.c_int
    lib.transcribe_batch_n_segments.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.transcribe_batch_get_segment.restype = ctypes.c_int
    lib.transcribe_batch_get_segment.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(_Segment),
    ]
    lib.transcribe_batch_n_words.restype = ctypes.c_int
    lib.transcribe_batch_n_words.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.transcribe_batch_get_word.restype = ctypes.c_int
    lib.transcribe_batch_get_word.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(_Word),
    ]

    expected_structs: list[tuple[str, int, type[ctypes.Structure]]] = [
        ("transcribe_model_load_params", TRANSCRIBE_ABI_MODEL_LOAD_PARAMS, _ModelLoadParams),
        ("transcribe_session_params", TRANSCRIBE_ABI_SESSION_PARAMS, _SessionParams),
        ("transcribe_run_params", TRANSCRIBE_ABI_RUN_PARAMS, _RunParams),
        ("transcribe_segment", TRANSCRIBE_ABI_SEGMENT, _Segment),
        ("transcribe_word", TRANSCRIBE_ABI_WORD, _Word),
        ("transcribe_ext", TRANSCRIBE_ABI_EXT, _TranscribeExt),
    ]
    for name, abi_id, cls in expected_structs:
        native_size = int(lib.transcribe_abi_struct_size(abi_id))
        py_size = ctypes.sizeof(cls)
        # Structs only grow by appending fields, and the library writes at most its own
        # sizeof(struct). A Python struct at least as large is safe (older library: the extra tail
        # stays zero = default); a smaller one would be overrun by *_init(), so refuse it.
        if native_size > py_size:
            raise RuntimeError(
                f"libtranscribe is newer than these bindings ({name}: native={native_size} bytes, "
                f"python={py_size} bytes). Update parakeet-batch or use a matching transcribe.cpp release."
            )


def _load_library(override: Path | None = None, *, verbose: bool = False) -> ctypes.CDLL:
    global _PINNED_LOG_CB, _LOG_VERBOSE
    _LOG_VERBOSE = verbose
    lib_path = find_library(override)
    lib = _LOADED_LIBS.get(lib_path)
    if lib is None:
        if sys.platform == "win32":
            # Let Windows find ggml*.dll next to transcribe.dll.
            os.add_dll_directory(str(lib_path.parent))
        lib = ctypes.CDLL(str(lib_path))
        _configure_and_verify_lib(lib)
        _PINNED_LOG_CB = _LOG_CB_TYPE(_log_trampoline)
        lib.transcribe_log_set(_PINNED_LOG_CB, None)
        lib.transcribe_init_backends_default()
        _LOADED_LIBS[lib_path] = lib
    return lib


def _as_float_array(pcm) -> tuple[ctypes.Array[ctypes.c_float], int]:
    """Convert a 1-D float32 sequence/buffer/bytes into a contiguous ctypes c_float array."""
    if isinstance(pcm, ctypes.Array) and pcm._type_ is ctypes.c_float:
        return pcm, len(pcm)

    mv = memoryview(pcm)
    if mv.format == "f":
        n = len(mv)
        if n == 0:
            raise ValueError("PCM slice must be non-empty")
        arr_t = ctypes.c_float * n
        try:
            if not mv.readonly and mv.c_contiguous:
                return arr_t.from_buffer(mv), n
        except (TypeError, ValueError):
            pass
        return arr_t.from_buffer_copy(mv), n

    byte_view = mv.cast("B")
    if len(byte_view) % 4 != 0 or len(byte_view) == 0:
        raise ValueError("PCM byte buffer must be non-empty and a multiple of 4 bytes (float32)")
    n = len(byte_view) // 4
    arr_t = ctypes.c_float * n
    return arr_t.from_buffer_copy(byte_view), n


def _spread_text_words(text: str, t0_ms: int, t1_ms: int) -> list[Word]:
    """Distribute whitespace-split words linearly across [t0_ms, t1_ms] for segment-only models."""
    tokens = text.split()
    if not tokens:
        return []
    span = max(len(tokens), t1_ms - t0_ms)
    total_chars = sum(max(1, len(t)) for t in tokens)
    words: list[Word] = []
    acc_chars = 0
    for tok in tokens:
        w_chars = max(1, len(tok))
        s = t0_ms + round(span * acc_chars / total_chars)
        acc_chars += w_chars
        e = max(s + 1, t0_ms + round(span * acc_chars / total_chars))
        words.append(Word(text=tok, start_ms=s, end_ms=e))
    return words


@dataclass
class TranscribeEngine:
    """High-level wrapper over a loaded transcribe.cpp model and reusable session."""

    model_path: Path
    backend: str = "auto"
    n_threads: int = 0
    library_path: Path | None = None
    verbose: bool = False

    def __post_init__(self) -> None:
        self.model_path = Path(self.model_path).expanduser().resolve()
        if not self.model_path.is_file():
            raise FileNotFoundError(f"Model file not found: {self.model_path}")
        if self.backend not in _BACKENDS:
            raise ValueError(f"Unknown backend {self.backend!r}. Expected one of {sorted(_BACKENDS)}")

        self._lib = _load_library(self.library_path, verbose=self.verbose)
        self._model = ctypes.c_void_p(None)
        self._session = ctypes.c_void_p(None)
        self._closed = False

        mp = _ModelLoadParams()
        self._lib.transcribe_model_load_params_init(ctypes.byref(mp))
        mp.backend = _BACKENDS[self.backend]

        st = self._lib.transcribe_model_load_file(
            os.fsencode(self.model_path),
            ctypes.byref(mp),
            ctypes.byref(self._model),
        )
        self._check_status(st, f"loading model {self.model_path}")

        try:
            sp = _SessionParams()
            self._lib.transcribe_session_params_init(ctypes.byref(sp))
            sp.n_threads = int(self.n_threads)
            sp.kv_type = TRANSCRIBE_KV_TYPE_AUTO
            sp.n_ctx = 0
            st = self._lib.transcribe_session_init(
                self._model,
                ctypes.byref(sp),
                ctypes.byref(self._session),
            )
            self._check_status(st, "initializing transcribe session")

            self.backend_name = self._decode_cstr(self._lib.transcribe_model_backend(self._model))
            self.arch = self._decode_cstr(self._lib.transcribe_model_arch_string(self._model))
            self.variant = self._decode_cstr(self._lib.transcribe_model_variant_string(self._model))
        except Exception:
            self.close()
            raise

    def __enter__(self) -> "TranscribeEngine":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        """Release C session and model handles (idempotent)."""
        if self._closed:
            return
        self._closed = True
        if self._session and self._session.value:
            self._lib.transcribe_session_free(self._session)
            self._session = ctypes.c_void_p(None)
        if self._model and self._model.value:
            self._lib.transcribe_model_free(self._model)
            self._model = ctypes.c_void_p(None)

    def _decode_cstr(self, raw: bytes | None) -> str:
        return raw.decode("utf-8", errors="replace") if raw else ""

    def _status_text(self, status: int) -> str:
        return self._decode_cstr(self._lib.transcribe_status_string(status)) or f"status={status}"

    def _check_status(self, status: int, action: str) -> None:
        if status != TRANSCRIBE_OK:
            raise RuntimeError(f"transcribe.cpp error while {action}: {self._status_text(status)} ({status})")

    def _make_run_params(self, timestamps: str) -> _RunParams:
        if timestamps not in _TIMESTAMP_MODES:
            raise ValueError(f"Invalid timestamps mode {timestamps!r}")
        rp = _RunParams()
        self._lib.transcribe_run_params_init(ctypes.byref(rp))
        rp.task = TRANSCRIBE_TASK_TRANSCRIBE
        rp.timestamps = _TIMESTAMP_MODES[timestamps]
        rp.pnc = TRANSCRIBE_PNC_MODE_DEFAULT
        rp.itn = TRANSCRIBE_ITN_MODE_DEFAULT
        rp.diarize = TRANSCRIBE_DIARIZE_MODE_DEFAULT
        return rp

    def _fallback_words_from_segments(
        self,
        full_text: str,
        duration_ms: int,
        *,
        item_idx: int | None = None,
    ) -> list[Word]:
        if item_idx is None:
            n_seg = int(self._lib.transcribe_n_segments(self._session))
        else:
            n_seg = int(self._lib.transcribe_batch_n_segments(self._session, item_idx))

        words: list[Word] = []
        s_buf = _Segment()
        for s_idx in range(n_seg):
            self._lib.transcribe_segment_init(ctypes.byref(s_buf))
            if item_idx is None:
                self._lib.transcribe_get_segment(self._session, s_idx, ctypes.byref(s_buf))
            else:
                self._lib.transcribe_batch_get_segment(self._session, item_idx, s_idx, ctypes.byref(s_buf))
            seg_text = self._decode_cstr(s_buf.text).strip()
            if not seg_text:
                continue
            t0 = max(0, int(s_buf.t0_ms))
            t1 = int(s_buf.t1_ms)
            if t1 <= t0:
                t0, t1 = 0, max(1, duration_ms)
            words.extend(_spread_text_words(seg_text, t0, t1))

        if not words and full_text.strip():
            words = _spread_text_words(full_text.strip(), 0, max(1, duration_ms))
        return words

    def _read_session_result(self, status: int, duration_ms: int) -> TranscriptionChunkResult:
        text = self._decode_cstr(self._lib.transcribe_full_text(self._session))
        n_words = int(self._lib.transcribe_n_words(self._session))
        words: list[Word] = []
        w_buf = _Word()
        for idx in range(n_words):
            self._lib.transcribe_word_init(ctypes.byref(w_buf))
            self._lib.transcribe_get_word(self._session, idx, ctypes.byref(w_buf))
            w_text = self._decode_cstr(w_buf.text)
            if w_text:
                words.append(Word(text=w_text, start_ms=int(w_buf.t0_ms), end_ms=int(w_buf.t1_ms)))
        if not words and text.strip():
            words = self._fallback_words_from_segments(text, duration_ms)
        return TranscriptionChunkResult(text=text, words=words, status=status)

    def _read_batch_item(self, item_idx: int, duration_ms: int) -> TranscriptionChunkResult:
        ust = int(self._lib.transcribe_batch_status(self._session, item_idx))
        if ust not in (
            TRANSCRIBE_OK,
            TRANSCRIBE_ERR_OUTPUT_TRUNCATED,
            TRANSCRIBE_ERR_OUTPUT_REPETITION,
        ):
            raise RuntimeError(
                f"transcribe_run_batch item {item_idx} failed: {self._status_text(ust)} ({ust})"
            )
        text = self._decode_cstr(self._lib.transcribe_batch_full_text(self._session, item_idx))
        n_words = int(self._lib.transcribe_batch_n_words(self._session, item_idx))
        words: list[Word] = []
        w_buf = _Word()
        for w_idx in range(n_words):
            self._lib.transcribe_word_init(ctypes.byref(w_buf))
            self._lib.transcribe_batch_get_word(self._session, item_idx, w_idx, ctypes.byref(w_buf))
            w_text = self._decode_cstr(w_buf.text)
            if w_text:
                words.append(Word(text=w_text, start_ms=int(w_buf.t0_ms), end_ms=int(w_buf.t1_ms)))
        if not words and text.strip():
            words = self._fallback_words_from_segments(text, duration_ms, item_idx=item_idx)
        return TranscriptionChunkResult(text=text, words=words, status=ust)

    def transcribe_pcm(self, pcm, *, timestamps: str = "auto") -> TranscriptionChunkResult:
        """Transcribe a single 16 kHz mono float32 PCM slice."""
        if self._closed:
            raise RuntimeError("TranscribeEngine is closed")
        arr, n_samples = _as_float_array(pcm)
        rp = self._make_run_params(timestamps)
        st = int(
            self._lib.transcribe_run(
                self._session,
                ctypes.cast(arr, ctypes.POINTER(ctypes.c_float)),
                n_samples,
                ctypes.byref(rp),
            )
        )
        if st not in (
            TRANSCRIBE_OK,
            TRANSCRIBE_ERR_OUTPUT_TRUNCATED,
            TRANSCRIBE_ERR_OUTPUT_REPETITION,
        ):
            self._check_status(st, "running transcribe_run")
        return self._read_session_result(st, round(n_samples * 1000.0 / 16000.0))

    def transcribe_pcm_batch(
        self,
        pcms: Sequence,
        *,
        timestamps: str = "auto",
    ) -> list[TranscriptionChunkResult]:
        """Transcribe a batch of 16 kHz mono float32 PCM slices via transcribe_run_batch."""
        if self._closed:
            raise RuntimeError("TranscribeEngine is closed")
        n = len(pcms)
        if n == 0:
            return []
        if n == 1:
            return [self.transcribe_pcm(pcms[0], timestamps=timestamps)]

        keepalive: list[ctypes.Array[ctypes.c_float]] = []
        ptr_arr = (ctypes.POINTER(ctypes.c_float) * n)()
        len_arr = (ctypes.c_int * n)()
        durations_ms: list[int] = []
        for idx, pcm in enumerate(pcms):
            arr, n_samples = _as_float_array(pcm)
            keepalive.append(arr)
            ptr_arr[idx] = ctypes.cast(arr, ctypes.POINTER(ctypes.c_float))
            len_arr[idx] = n_samples
            durations_ms.append(round(n_samples * 1000.0 / 16000.0))

        rp = self._make_run_params(timestamps)
        st = int(
            self._lib.transcribe_run_batch(
                self._session,
                ptr_arr,
                len_arr,
                n,
                ctypes.byref(rp),
            )
        )
        n_res = int(self._lib.transcribe_batch_n_results(self._session))
        if st != TRANSCRIBE_OK and n_res == 0:
            self._check_status(st, "running transcribe_run_batch")

        return [self._read_batch_item(idx, durations_ms[idx]) for idx in range(n)]
