"""GGUF model metadata inspection, discovery, and interactive selection."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Sequence, TextIO

from .config import get_saved_model, save_model_choice

NON_ASR_ARCHS = frozenset({"silero_vad", "sortformer", "smart_turn", "sava", "ecapa_tdnn"})

KNOWN_ASR_ARCHS = frozenset(
    {
        "parakeet",
        "whisper",
        "cohere_asr",
        "canary",
        "canary_qwen",
        "qwen3_asr",
        "sensevoice",
        "gigaam",
        "moonshine",
        "moonshine_streaming",
        "granite",
        "granite_speech",
        "granite_speech5_ctc",
        "voxtral",
        "voxtral_realtime",
        "moss",
        "funasr_nano",
        "medasr",
    }
)

# GGUF scalar type -> struct format character (type 8=string, type 9=array)
_GGUF_SCALAR_FMTS: dict[int, str] = {
    0: "<B",  # UINT8
    1: "<b",  # INT8
    2: "<H",  # UINT16
    3: "<h",  # INT16
    4: "<I",  # UINT32
    5: "<i",  # INT32
    6: "<f",  # FLOAT32
    7: "<?",  # BOOL
    10: "<Q",  # UINT64
    11: "<q",  # INT64
    12: "<d",  # FLOAT64
}

_GGUF_FIXED_SIZES: dict[int, int] = {
    0: 1,
    1: 1,
    2: 2,
    3: 2,
    4: 4,
    5: 4,
    6: 4,
    7: 1,
    10: 8,
    11: 8,
    12: 8,
}

_MAX_REASONABLE_KV = 100_000


@dataclass(frozen=True)
class GgufModelInfo:
    """Summary metadata read from a GGUF header."""

    path: Path
    size_bytes: int
    architecture: str | None
    name: str | None
    variant: str | None
    is_asr: bool


def _read_exact(fh: BinaryIO, n: int) -> bytes:
    data = fh.read(n)
    if len(data) != n:
        raise ValueError("unexpected EOF reading GGUF header")
    return data


def _read_gguf_string(fh: BinaryIO) -> str:
    (length,) = struct.unpack("<Q", _read_exact(fh, 8))
    if length > 16 * 1024 * 1024:
        raise ValueError(f"unreasonable GGUF string length: {length}")
    return _read_exact(fh, length).decode("utf-8", errors="replace")


def _skip_gguf_string(fh: BinaryIO) -> None:
    (length,) = struct.unpack("<Q", _read_exact(fh, 8))
    if length > 64 * 1024 * 1024:
        raise ValueError(f"unreasonable GGUF string length: {length}")
    fh.seek(length, os.SEEK_CUR)


def _read_or_skip_gguf_value(fh: BinaryIO, vtype: int, keep: bool) -> object | None:
    if vtype in _GGUF_SCALAR_FMTS:
        size = _GGUF_FIXED_SIZES[vtype]
        if not keep:
            fh.seek(size, os.SEEK_CUR)
            return None
        return struct.unpack(_GGUF_SCALAR_FMTS[vtype], _read_exact(fh, size))[0]
    if vtype == 8:  # STRING
        if not keep:
            _skip_gguf_string(fh)
            return None
        return _read_gguf_string(fh)
    if vtype == 9:  # ARRAY
        elem_type, count = struct.unpack("<IQ", _read_exact(fh, 12))
        if elem_type in _GGUF_FIXED_SIZES:
            fh.seek(count * _GGUF_FIXED_SIZES[elem_type], os.SEEK_CUR)
            return None
        if elem_type == 8:
            for _ in range(count):
                _skip_gguf_string(fh)
            return None
        for _ in range(count):
            _read_or_skip_gguf_value(fh, elem_type, False)
        return None
    raise ValueError(f"unknown GGUF value type: {vtype}")


def read_gguf_info(path: Path) -> GgufModelInfo:
    """Parse key metadata fields from a GGUF file header without loading weights."""
    resolved = Path(path).expanduser()
    size_bytes = resolved.stat().st_size
    arch: str | None = None
    name: str | None = None
    variant: str | None = None
    has_stt_key = False
    wanted_keys = {"general.architecture", "general.name", "stt.variant"}

    try:
        with resolved.open("rb") as fh:
            magic = fh.read(4)
            if magic != b"GGUF":
                raise ValueError("not a GGUF file")
            (version,) = struct.unpack("<I", _read_exact(fh, 4))
            if version not in (2, 3):
                raise ValueError(f"unsupported GGUF version: {version}")
            _n_tensors, n_kv = struct.unpack("<QQ", _read_exact(fh, 16))
            if n_kv > _MAX_REASONABLE_KV:
                raise ValueError(f"unreasonable KV count: {n_kv}")

            for _ in range(n_kv):
                key = _read_gguf_string(fh)
                (vtype,) = struct.unpack("<I", _read_exact(fh, 4))
                if key.startswith("stt."):
                    has_stt_key = True
                keep = key in wanted_keys
                val = _read_or_skip_gguf_value(fh, vtype, keep)
                if keep and isinstance(val, str):
                    if key == "general.architecture":
                        arch = val
                    elif key == "general.name":
                        name = val
                    elif key == "stt.variant":
                        variant = val
    except (OSError, ValueError, struct.error):
        return GgufModelInfo(
            path=resolved,
            size_bytes=size_bytes,
            architecture=None,
            name=None,
            variant=None,
            is_asr=False,
        )

    is_asr = (arch in KNOWN_ASR_ARCHS) or (has_stt_key and arch not in NON_ASR_ARCHS)
    return GgufModelInfo(
        path=resolved,
        size_bytes=size_bytes,
        architecture=arch,
        name=name,
        variant=variant,
        is_asr=is_asr,
    )


def _default_search_dirs() -> list[Path]:
    home = Path.home()
    dirs: list[Path] = []
    if sys.platform == "darwin":
        dirs.extend(
            [
                home / "Library" / "Application Support" / "hex" / "models",
                home / "Library" / "Application Support" / "handy" / "models",
            ]
        )
    dirs.extend(
        [
            home / ".cache" / "huggingface",
            home / ".local" / "share" / "models",
            home / "models",
            Path.cwd() / "models",
        ]
    )
    return dirs


def _mdfind_gguf_paths(timeout_s: float = 10.0) -> list[Path]:
    if sys.platform != "darwin" or shutil.which("mdfind") is None:
        return []
    try:
        proc = subprocess.run(
            ["mdfind", "-name", ".gguf"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode != 0:
        return []
    paths: list[Path] = []
    for line in proc.stdout.splitlines():
        raw = line.strip()
        if raw:
            paths.append(Path(raw))
    return paths


def discover_gguf_models(
    extra_dirs: Sequence[Path] | None = None,
    *,
    use_mdfind: bool = True,
    include_default_dirs: bool = True,
) -> list[GgufModelInfo]:
    """Locate .gguf files on the system and parse their GGUF header metadata."""
    candidates: list[Path] = []
    if use_mdfind:
        candidates.extend(_mdfind_gguf_paths())

    search_dirs: list[Path] = []
    if include_default_dirs:
        search_dirs.extend(_default_search_dirs())
    if extra_dirs:
        search_dirs.extend(Path(d).expanduser() for d in extra_dirs)

    for directory in search_dirs:
        if directory.is_dir():
            try:
                for p in directory.rglob("*.gguf"):
                    candidates.append(p)
            except OSError:
                continue

    seen: set[Path] = set()
    infos: list[GgufModelInfo] = []
    for path in candidates:
        if path.suffix.lower() != ".gguf":
            continue
        try:
            display_path = path.expanduser().absolute()
            if not display_path.is_file():
                continue
            resolved = display_path.resolve()
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        # Preserve symlink filename (e.g. Hugging Face snapshot *.gguf -> blobs/<sha256>).
        infos.append(read_gguf_info(display_path))

    infos.sort(
        key=lambda m: (
            0 if m.is_asr else 1,
            0 if m.architecture == "parakeet" else 1,
            m.path.name.lower(),
            str(m.path),
        )
    )
    return infos


def _format_size(size_bytes: int) -> str:
    if size_bytes >= 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 ** 3):.2f} GB"
    return f"{size_bytes / (1024 ** 2):.0f} MB"


def clean_user_path(raw: str) -> Path | None:
    """Turn a typed or drag-and-dropped path (quoted or backslash-escaped) into a Path."""
    import shlex

    text = raw.strip()
    if not text:
        return None
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = [text.strip("'\"")]
    joined = " ".join(parts) if parts else text
    return Path(joined).expanduser()


def select_model_interactive(
    candidates: list[GgufModelInfo],
    *,
    input_fn: Callable[[str], str] = input,
    err_stream: TextIO = sys.stderr,
    is_tty: bool | None = None,
) -> Path:
    """Prompt the user to choose a discovered GGUF model by number, or type/drag in a path."""
    asr_models = [c for c in candidates if c.is_asr]
    non_asr = [c for c in candidates if not c.is_asr]
    display_list = asr_models if asr_models else candidates

    tty = sys.stdin.isatty() if is_tty is None else is_tty
    if not tty:
        if not candidates:
            raise FileNotFoundError(
                "No .gguf ASR model files found on this system. Download a compatible GGUF model from "
                "https://huggingface.co/handy-computer (e.g. parakeet-unified-en-0.6b-gguf) "
                "and pass --model /path/to/model.gguf."
            )
        listed = "\n".join(f"  - {c.path}" for c in display_list)
        raise RuntimeError(
            "No --model specified and no saved model in config; cannot prompt interactively "
            "without a TTY. Pass --model PATH or run interactively once.\n"
            f"Discovered models:\n{listed}"
        )

    if display_list:
        if asr_models and non_asr:
            skipped = ", ".join(c.path.name for c in non_asr)
            print(f"Skipping {len(non_asr)} non-ASR GGUF file(s): {skipped}", file=err_stream)
        print("Available ASR GGUF models:" if asr_models else "Available GGUF files:", file=err_stream)
        for idx, info in enumerate(display_list, start=1):
            meta_parts = [p for p in (info.name, info.architecture, _format_size(info.size_bytes)) if p]
            print(f"  [{idx}] {info.path.name} ({', '.join(meta_parts)})", file=err_stream)
            print(f"      {info.path}", file=err_stream)
        prompt = f"Select model [1-{len(display_list)}] or type/drag a .gguf path (default 1): "
    else:
        print(
            "No .gguf models found automatically. Download one from https://huggingface.co/handy-computer "
            "(e.g. parakeet-unified-en-0.6b-gguf).",
            file=err_stream,
        )
        prompt = "Type or drag the path to your .gguf model: "

    while True:
        print(prompt, end="", file=err_stream, flush=True)
        try:
            raw = input_fn("")
        except EOFError as exc:
            raise RuntimeError("Model selection aborted (EOF).") from exc
        choice_str = raw.strip()
        if choice_str == "" and display_list:
            return display_list[0].path
        if choice_str.isdigit() and display_list:
            choice = int(choice_str)
            if 1 <= choice <= len(display_list):
                return display_list[choice - 1].path
            print(f"Invalid selection {choice_str!r}.", file=err_stream)
            continue
        typed = clean_user_path(choice_str)
        if typed is not None and typed.is_file():
            info = read_gguf_info(typed)
            if info.architecture is None:
                print(f"Not a readable GGUF file: {typed}", file=err_stream)
                continue
            if not info.is_asr:
                print(f"Warning: {typed.name} does not look like a speech-recognition model.", file=err_stream)
            return typed.resolve()
        print(f"Not a number in the list or an existing file: {choice_str!r}", file=err_stream)


def resolve_model_path(
    cli_model: str | Path | None,
    *,
    choose_model: bool = False,
    config_path: Path | None = None,
    extra_dirs: Sequence[Path] | None = None,
    use_mdfind: bool = True,
    input_fn: Callable[[str], str] = input,
    err_stream: TextIO = sys.stderr,
    is_tty: bool | None = None,
) -> Path:
    """Resolve the model path from --model, saved config.json, or interactive discovery."""
    if cli_model is not None:
        model_path = Path(cli_model).expanduser().resolve()
        if not model_path.is_file():
            raise FileNotFoundError(f"Model file not found: {model_path}")
        return model_path

    if not choose_model:
        saved = get_saved_model(config_path)
        if saved is not None:
            return saved

    candidates = discover_gguf_models(extra_dirs=extra_dirs, use_mdfind=use_mdfind)
    selected = select_model_interactive(
        candidates,
        input_fn=input_fn,
        err_stream=err_stream,
        is_tty=is_tty,
    )
    cfg_written = save_model_choice(selected, config_path)
    print(f"Saved default model to {cfg_written}", file=err_stream)
    return selected
