"""Guided terminal mode: pick a model, drop in files, choose output, transcribe.

Started by running `parakeet-batch` with no arguments (or with `-i`). Uses only the
standard library; paths can be typed (with Tab completion) or dragged into the terminal.
"""

from __future__ import annotations

import glob
import os
import shlex
import sys
from pathlib import Path
from typing import Callable, TextIO

from .config import get_saved_model, save_model_choice
from .models import clean_user_path, discover_gguf_models, select_model_interactive

InputFn = Callable[[str], str]


def _enable_path_completion() -> None:
    """Turn on Tab completion of file paths for input() when readline is available."""
    try:
        import readline
    except ImportError:  # e.g. Windows without pyreadline
        return

    def complete(text: str, state: int) -> str | None:
        expanded = os.path.expanduser(text)
        matches = [m + ("/" if os.path.isdir(m) else "") for m in glob.glob(expanded + "*")]
        if text.startswith("~"):
            home = os.path.expanduser("~")
            matches = ["~" + m[len(home):] if m.startswith(home) else m for m in matches]
        return sorted(matches)[state] if state < len(matches) else None

    readline.set_completer_delims(" \t\n;")
    readline.set_completer(complete)
    if "libedit" in (readline.__doc__ or ""):
        readline.parse_and_bind("bind ^I rl_complete")
    else:
        readline.parse_and_bind("tab: complete")


def split_dropped_paths(raw: str) -> list[Path]:
    """Split one input line into paths. Handles quotes and backslash-escaped spaces from drag & drop."""
    text = raw.strip()
    if not text:
        return []
    single = clean_user_path(text)
    if single is not None and single.exists():
        return [single]
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = [text]
    return [Path(p).expanduser() for p in parts]


def _ask(prompt: str, input_fn: InputFn, out: TextIO, default: str = "") -> str:
    print(prompt, end="", file=out, flush=True)
    value = input_fn("").strip()
    return value or default


def _yes(prompt: str, input_fn: InputFn, out: TextIO, default: bool) -> bool:
    hint = "Y/n" if default else "y/N"
    answer = _ask(f"{prompt} [{hint}]: ", input_fn, out).lower()
    if not answer:
        return default
    return answer.startswith("y")


def choose_model(cli_model: Path | None, input_fn: InputFn, out: TextIO) -> Path:
    """Use --model if given, else offer the saved model, else discover / ask for a path."""
    if cli_model is not None:
        path = Path(cli_model).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Model file not found: {path}")
        return path

    saved = get_saved_model()
    if saved is not None:
        print(f"Model: {saved}", file=out)
        if _yes("Use this model?", input_fn, out, default=True):
            return saved

    print("Looking for .gguf models on this computer ...", file=out, flush=True)
    chosen = select_model_interactive(discover_gguf_models(), input_fn=input_fn, err_stream=out, is_tty=True)
    print(f"Saved as default model in {save_model_choice(chosen)}", file=out)
    return chosen


def choose_inputs(input_fn: InputFn, out: TextIO) -> list[Path]:
    """Ask for one or more files/folders until at least one valid input is given."""
    from .cli import collect_inputs

    while True:
        raw = _ask("\nDrag files or a folder here (or type a path), then press Enter: ", input_fn, out)
        paths = split_dropped_paths(raw)
        if not paths:
            continue
        try:
            inputs = collect_inputs(paths)
        except FileNotFoundError as exc:
            print(f"  {exc}", file=out)
            continue
        for p in inputs:
            print(f"  + {p}", file=out)
        return inputs


def choose_output_dir(default: Path | None, input_fn: InputFn, out: TextIO) -> Path | None:
    label = str(default) if default else "next to each input file"
    raw = _ask(f"Output folder (Enter = {label}): ", input_fn, out)
    if not raw:
        return default
    return clean_user_path(raw)


def choose_formats(default: list[str], input_fn: InputFn, out: TextIO) -> list[str]:
    from .cli import parse_formats

    while True:
        raw = _ask(f"Formats txt,srt,json (Enter = {','.join(default)}): ", input_fn, out)
        if not raw:
            return default
        try:
            return parse_formats(raw)
        except ValueError as exc:
            print(f"  {exc}", file=out)


def run_interactive(
    opts,
    *,
    cli_model: Path | None = None,
    input_fn: InputFn | None = None,
    out: TextIO = sys.stderr,
) -> int:
    """Run the guided session. `opts` is a cli.RunOptions; its model/output/formats get filled in."""
    from .cli import transcribe_files

    if input_fn is None:
        _enable_path_completion()
        input_fn = input

    print("parakeet-batch — offline transcription (Ctrl+C to quit)\n", file=out)
    try:
        opts.model_path = choose_model(cli_model, input_fn, out)
        exit_code = 0
        while True:
            inputs = choose_inputs(input_fn, out)
            opts.output_dir = choose_output_dir(opts.output_dir, input_fn, out)
            opts.formats = choose_formats(opts.formats, input_fn, out)
            print("", file=out)
            exit_code = transcribe_files(inputs, opts) or exit_code
            if not _yes("\nTranscribe more files?", input_fn, out, default=False):
                return exit_code
    except (KeyboardInterrupt, EOFError):
        print("\nBye.", file=out)
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=out)
        return 1
