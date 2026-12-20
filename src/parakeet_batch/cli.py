"""Command-line interface for parakeet-batch."""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

from . import __version__
from .audio import decode_audio_to_pcm, open_pcm_view
from .chunker import AudioChunk, plan_chunks
from .engine import TranscribeEngine
from .formatting import build_cues, format_json, format_srt, format_txt
from .merger import merge_chunk_words
from .config import save_model_choice
from .models import resolve_model_path
from .types import Word

VALID_FORMATS = ("txt", "srt", "json")
DEFAULT_CHUNK_SEC = 30.0
DEFAULT_OVERLAP_SEC = 2.0
DEFAULT_BATCH_SIZE = 4


ProgressFn = Callable[[str, float], None]
"""Progress hook: ``on_progress(stage, fraction)`` with stage in ``decoding``/``transcribing``/``writing``."""


class _ProgressReporter:
    """Render transcription progress to stderr for both TTY and non-TTY streams."""

    def __init__(
        self,
        total: int,
        *,
        label: str = "Transcribing",
        quiet: bool = False,
        callback: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.total = max(1, total)
        self.label = label
        self.quiet = quiet
        self.callback = callback
        self.is_tty = sys.stderr.isatty()
        self._last_pct = -1
        self._start = time.perf_counter()

    def update(self, done: int, detail: str = "") -> None:
        clamped = min(self.total, max(0, done))
        if self.callback is not None:
            self.callback(clamped / self.total)
        if self.quiet:
            return
        pct = int(round((clamped / self.total) * 100))
        elapsed = time.perf_counter() - self._start

        if self.is_tty:
            bar_w = 24
            filled = int(round((clamped / self.total) * bar_w))
            bar = "#" * filled + "-" * (bar_w - filled)
            suffix = f" ({detail})" if detail else ""
            msg = f"\r{self.label}: [{bar}] {pct:3d}% [{elapsed:5.1f}s]{suffix}"
            print(msg, end="", file=sys.stderr, flush=True)
        else:
            if clamped == self.total or self._last_pct < 0 or (pct - self._last_pct) >= 10:
                self._last_pct = pct
                suffix = f" ({detail})" if detail else ""
                print(f"{self.label}: {pct:3d}% [{elapsed:5.1f}s]{suffix}", file=sys.stderr, flush=True)

    def finish(self) -> None:
        if self.quiet:
            return
        if self.is_tty:
            print("", file=sys.stderr, flush=True)


def parse_formats(raw: str) -> list[str]:
    """Parse and validate a comma-separated list of output formats."""
    items = [part.strip().lower() for part in raw.split(",") if part.strip()]
    if not items:
        raise ValueError("--format cannot be empty; expected one or more of: txt, srt, json")
    seen: set[str] = set()
    ordered: list[str] = []
    for fmt in items:
        if fmt not in VALID_FORMATS:
            raise ValueError(f"Unsupported format {fmt!r}. Expected one of: {', '.join(VALID_FORMATS)}")
        if fmt not in seen:
            seen.add(fmt)
            ordered.append(fmt)
    return ordered


def _format_duration(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs = rem / 1000.0
    if hours > 0:
        return f"{hours}h {minutes:02d}m {secs:05.2f}s"
    if minutes > 0:
        return f"{minutes}m {secs:05.2f}s"
    return f"{secs:.2f}s"


def _run_chunked(
    engine: TranscribeEngine,
    pcm: memoryview,
    chunks: Sequence[AudioChunk],
    *,
    batch_size: int,
    progress: _ProgressReporter,
) -> list[Word]:
    n_chunks = len(chunks)
    if n_chunks == 0:
        return []

    chunk_word_lists: list[list[Word]] = [[] for _ in range(n_chunks)]
    processed_samples = 0

    if batch_size <= 1 or n_chunks == 1:
        for idx, ch in enumerate(chunks):
            res = engine.transcribe_pcm(pcm[ch.audio_start : ch.audio_end], timestamps="auto")
            chunk_word_lists[ch.index] = res.words
            processed_samples += ch.core_end - ch.core_start
            progress.update(processed_samples, f"chunk {idx + 1}/{n_chunks}")
        return merge_chunk_words(chunks, chunk_word_lists)

    # Sort chunks by audio length so batched encoder tensors minimize zero-padding.
    ordered_chunks = sorted(chunks, key=lambda c: c.n_samples)
    done_chunks = 0
    for start in range(0, n_chunks, batch_size):
        batch = ordered_chunks[start : start + batch_size]
        slices = [pcm[ch.audio_start : ch.audio_end] for ch in batch]
        results = engine.transcribe_pcm_batch(slices, timestamps="auto")
        for ch, res in zip(batch, results):
            chunk_word_lists[ch.index] = res.words
            processed_samples += ch.core_end - ch.core_start
            done_chunks += 1
        progress.update(processed_samples, f"chunks {done_chunks}/{n_chunks}")

    return merge_chunk_words(chunks, chunk_word_lists)


MEDIA_EXTS = frozenset(
    {
        ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aif", ".aiff", ".caf",
        ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".wmv", ".flv", ".mpg", ".mpeg", ".3gp",
    }
)


@dataclass
class RunOptions:
    """Everything needed to transcribe one or more files with a single loaded model."""

    model_path: Path
    output_dir: Path | None = None
    formats: list[str] = field(default_factory=lambda: ["txt", "srt"])
    backend: str = "auto"
    chunk_sec: float = DEFAULT_CHUNK_SEC
    overlap_sec: float = DEFAULT_OVERLAP_SEC
    batch_size: int = DEFAULT_BATCH_SIZE
    threads: int = 0
    library: Path | None = None
    quiet: bool = False
    verbose: bool = False


def collect_inputs(paths: Sequence[Path]) -> list[Path]:
    """Expand files and folders (top-level media files only) into a de-duplicated input list."""
    out: list[Path] = []
    seen: set[Path] = set()
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_dir():
            found = sorted(
                c for c in p.iterdir() if c.is_file() and c.suffix.lower() in MEDIA_EXTS and not c.name.startswith(".")
            )
            if not found:
                raise FileNotFoundError(f"No audio/video files found in folder: {p}")
            items = found
        elif p.is_file():
            items = [p]
        else:
            raise FileNotFoundError(f"Input not found: {p}")
        for item in items:
            if item not in seen:
                seen.add(item)
                out.append(item)
    return out


def output_paths_for(input_path: Path, opts: RunOptions) -> list[Path]:
    """Where `transcribe_one` writes its files: ``<output_dir or input dir>/<input stem>.<fmt>``."""
    out_dir = opts.output_dir.expanduser().resolve() if opts.output_dir else input_path.parent
    return [out_dir / f"{input_path.stem}.{fmt}" for fmt in opts.formats]


def transcribe_one(
    engine: TranscribeEngine,
    input_path: Path,
    opts: RunOptions,
    *,
    on_progress: Optional[ProgressFn] = None,
) -> list[Path]:
    """Decode, chunk, transcribe and write one input with an already-loaded engine.

    Returns the written output paths. ``on_progress(stage, fraction)`` (if given) is called
    from this thread as work advances, independently of ``opts.quiet``.
    """
    def report(stage: str, fraction: float) -> None:
        if on_progress is not None:
            on_progress(stage, max(0.0, min(1.0, fraction)))

    out_paths = output_paths_for(input_path, opts)
    out_dir = out_paths[0].parent if out_paths else input_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    wall_start = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="parakeet_batch_") as tmp_dir:
        if not opts.quiet:
            print(f"Decoding audio: {input_path.name} ...", file=sys.stderr, flush=True)
        report("decoding", 0.0)
        decoded = decode_audio_to_pcm(input_path, Path(tmp_dir) / "audio.f32")
        report("transcribing", 0.0)
        if not opts.quiet:
            print(f"Duration: {_format_duration(decoded.duration_s)}", file=sys.stderr, flush=True)

        with open_pcm_view(decoded.pcm_path) as pcm:
            if decoded.n_samples == 0:
                words: list[Word] = []
            else:
                chunks = plan_chunks(
                    decoded.n_samples,
                    decoded.silences,
                    pcm_f32=pcm,
                    target_chunk_s=opts.chunk_sec,
                    overlap_s=opts.overlap_sec,
                )
                progress = _ProgressReporter(
                    decoded.n_samples,
                    label=f"Transcribing ({len(chunks)} chunk{'s' if len(chunks) != 1 else ''})",
                    quiet=opts.quiet,
                    callback=lambda frac: report("transcribing", frac),
                )
                words = _run_chunked(engine, pcm, chunks, batch_size=opts.batch_size, progress=progress)
                progress.finish()

    elapsed_s = time.perf_counter() - wall_start
    total_dur_ms = round(decoded.duration_s * 1000)
    txt_content = format_txt(words)
    cues = build_cues(words, total_duration_ms=total_dur_ms if total_dur_ms > 0 else None)

    report("writing", 1.0)
    written: list[Path] = []
    for fmt, out_path in zip(opts.formats, out_paths):
        if fmt == "txt":
            content = txt_content
        elif fmt == "srt":
            content = format_srt(cues)
        else:
            content = format_json(
                input_path=input_path,
                model_path=opts.model_path,
                backend=engine.backend_name,
                duration_s=decoded.duration_s,
                elapsed_s=elapsed_s,
                text=txt_content,
                cues=cues,
                words=words,
            )
        out_path.write_text(content, encoding="utf-8")
        written.append(out_path)

    if not opts.quiet:
        rtf = (elapsed_s / decoded.duration_s) if decoded.duration_s > 0 else 0.0
        speedup = (decoded.duration_s / elapsed_s) if elapsed_s > 0 else 0.0
        print(
            f"Done in {elapsed_s:.2f}s for {_format_duration(decoded.duration_s)} audio "
            f"(RTF={rtf:.4f}, {speedup:.1f}x real-time)",
            file=sys.stderr,
        )
    return written


_transcribe_one = transcribe_one  # backwards-compatible private name


def transcribe_files(inputs: Sequence[Path], opts: RunOptions) -> int:
    """Load the model once and transcribe each input. Returns a process exit code."""
    t_load0 = time.perf_counter()
    try:
        engine_cm = TranscribeEngine(
            opts.model_path,
            backend=opts.backend,
            n_threads=opts.threads,
            library_path=opts.library,
            verbose=opts.verbose,
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    failures = 0
    with engine_cm as engine:
        if not opts.quiet:
            print(
                f"Model: {opts.model_path.name} (backend={engine.backend_name}, "
                f"loaded in {time.perf_counter() - t_load0:.2f}s)",
                file=sys.stderr,
                flush=True,
            )
        for idx, input_path in enumerate(inputs, start=1):
            if len(inputs) > 1 and not opts.quiet:
                print(f"\n[{idx}/{len(inputs)}] {input_path}", file=sys.stderr, flush=True)
            try:
                written = transcribe_one(engine, input_path, opts)
            except Exception as exc:
                failures += 1
                print(f"Error transcribing {input_path.name}: {exc}", file=sys.stderr)
                continue
            for out_path in written:
                print(out_path, flush=True)

    if len(inputs) > 1 and not opts.quiet:
        print(f"\nFinished {len(inputs) - failures}/{len(inputs)} file(s).", file=sys.stderr)
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parakeet-batch",
        description=(
            "Offline batch audio/video transcription powered by transcribe.cpp + GGUF ASR models. "
            "Run `parakeet-batch` with no arguments to open the drag-and-drop UI, "
            "`parakeet-batch cli` for guided terminal mode, or `parakeet-batch INPUT...` to transcribe directly. "
            "Other subcommands: `ui`, `fetch-engine`, `download-model`, `doctor`."
        ),
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        metavar="INPUT",
        help="Audio/video files or folders to transcribe (omit with `cli` or other options to start guided mode)",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Start guided terminal mode (same as `parakeet-batch cli`)",
    )
    parser.add_argument(
        "-m",
        "--model",
        type=Path,
        default=None,
        help="Path to ASR GGUF model (saved choice in ~/.config/parakeet-batch/config.json if omitted)",
    )
    parser.add_argument(
        "--set-model",
        type=Path,
        default=None,
        metavar="PATH",
        help="Save PATH as the default model and exit",
    )
    parser.add_argument(
        "--choose-model",
        action="store_true",
        help="Re-discover local .gguf files, prompt to choose one, and save it as the default",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        dest="output_dir",
        type=Path,
        default=None,
        help="Output directory (default: same directory as each INPUT)",
    )
    parser.add_argument(
        "--format",
        default="txt,srt",
        help="Comma-separated output formats from {txt,srt,json} (default: txt,srt)",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "metal", "vulkan", "cuda", "rocm", "cpu"),
        default="auto",
        help="Compute backend (default: auto)",
    )
    parser.add_argument(
        "--chunk-sec",
        type=float,
        default=DEFAULT_CHUNK_SEC,
        help=f"Target chunk duration in seconds (default: {DEFAULT_CHUNK_SEC:g})",
    )
    parser.add_argument(
        "--overlap-sec",
        type=float,
        default=DEFAULT_OVERLAP_SEC,
        help=f"Total overlap between adjacent chunks in seconds (default: {DEFAULT_OVERLAP_SEC:g})",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=f"Max chunks per batched inference call (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=0,
        help="CPU threads for host decoding / CPU backend (default: 0 = auto)",
    )
    parser.add_argument(
        "--library",
        type=Path,
        default=None,
        help="Optional explicit path to libtranscribe shared library",
    )
    parser.add_argument("-q", "--quiet", action="store_true", help="Suppress progress bar and info output")
    parser.add_argument("-v", "--verbose", action="store_true", help="Show transcribe.cpp backend logs")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _stdin_is_tty() -> bool:
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):  # stdin closed or replaced
        return False


def _stdout_is_tty() -> bool:
    try:
        return sys.stdout is not None and sys.stdout.isatty()
    except (AttributeError, ValueError):  # stdout closed or replaced
        return False


def _is_interactive_tty() -> bool:
    return _stdin_is_tty() and _stdout_is_tty()


SHORT_USAGE = """\
usage: parakeet-batch                 open the drag-and-drop UI (needs a terminal)
       parakeet-batch INPUT... [opts] transcribe files or folders
       parakeet-batch cli [opts]      guided terminal mode
       parakeet-batch ui [--port N] [--no-browser]
       parakeet-batch doctor | fetch-engine | download-model
Run `parakeet-batch --help` for all options."""


def main(argv: Sequence[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if not raw_args:
        # The single-file binary is often double-clicked (no terminal), so it always gets the UI.
        # Otherwise a script or pipe without arguments must not end up waiting on a server.
        if getattr(sys, "frozen", False) or _is_interactive_tty():
            from .ui.server import main as ui_main

            return ui_main([])
        print(SHORT_USAGE, file=sys.stderr)
        print("parakeet-batch: error: no INPUT given and not running in a terminal", file=sys.stderr)
        return 2

    parse_args = raw_args
    if not Path(raw_args[0]).exists():
        cmd = raw_args[0]
        if cmd == "ui":
            from .ui.server import main as ui_main

            return ui_main(raw_args[1:])
        if cmd == "fetch-engine":
            from .fetch_engine import main as fetch_engine_main

            return fetch_engine_main(raw_args[1:])
        if cmd == "download-model":
            from .catalog import main as download_model_main

            return download_model_main(raw_args[1:])
        if cmd == "doctor":
            from .doctor import main as doctor_main

            return doctor_main(raw_args[1:])
        if cmd == "cli":
            parse_args = raw_args[1:]

    parser = build_parser()
    args = parser.parse_args(parse_args)

    try:
        formats = parse_formats(args.format)
    except ValueError as exc:
        parser.error(str(exc))
    if args.chunk_sec <= 0:
        parser.error("--chunk-sec must be positive")
    if args.overlap_sec < 0:
        parser.error("--overlap-sec must be non-negative")
    if args.batch_size < 1:
        parser.error("--batch-size must be >= 1")

    if args.set_model is not None:
        model = Path(args.set_model).expanduser().resolve()
        if not model.is_file():
            print(f"Error: model file not found: {model}", file=sys.stderr)
            return 1
        print(f"Saved default model to {save_model_choice(model)}", file=sys.stderr)
        return 0

    opts = RunOptions(
        model_path=Path(),
        output_dir=args.output_dir,
        formats=formats,
        backend=args.backend,
        chunk_sec=args.chunk_sec,
        overlap_sec=args.overlap_sec,
        batch_size=args.batch_size,
        threads=args.threads,
        library=args.library,
        quiet=args.quiet,
        verbose=args.verbose,
    )

    if args.interactive or not args.inputs:
        if not _stdin_is_tty():
            parser.error("no INPUT given (guided mode needs a terminal; pass INPUT files or run `parakeet-batch ui`)")
        from .interactive import run_interactive

        return run_interactive(opts, cli_model=args.model)

    try:
        inputs = collect_inputs(args.inputs)
        opts.model_path = resolve_model_path(args.model, choose_model=args.choose_model)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return transcribe_files(inputs, opts)
