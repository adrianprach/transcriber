"""Native file/folder pickers and "open folder" for the UI server.

Command construction is kept in pure ``build_*`` functions (easy to test); running them
is done by :func:`run_dialog` / :func:`open_in_file_manager`.

- macOS: ``osascript`` (AppleScript ``choose file`` / ``choose folder``), ``open``.
- Linux: ``zenity``, falling back to ``kdialog``; ``xdg-open``. Needs a graphical session.
- Elsewhere (Windows): no native pickers (the UI falls back to browser uploads); ``os.startfile``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

WhichFn = Callable[[str], Optional[str]]

FILES_PROMPT = "Choose audio or video files to transcribe"
FOLDER_PROMPT = "Choose the output folder for transcripts"
MODEL_PROMPT = "Choose a GGUF speech model"


class DialogError(RuntimeError):
    """A native dialog could not be shown (not a user cancel)."""


def _as_quote(text: str) -> str:
    """Quote a Python string as an AppleScript string literal."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _has_display(env: Mapping[str, str]) -> bool:
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def dialog_tool(platform: str, which: WhichFn = shutil.which, env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Return the picker tool to use ("osascript", "zenity", "kdialog") or None if unavailable."""
    env = os.environ if env is None else env
    if platform == "darwin":
        return "osascript" if which("osascript") else None
    if platform.startswith("linux") or "bsd" in platform:
        if not _has_display(env):
            return None
        for tool in ("zenity", "kdialog"):
            if which(tool):
                return tool
    return None


def dialogs_available(platform: str = sys.platform, which: WhichFn = shutil.which) -> bool:
    """True if native pickers can be shown on this machine."""
    return dialog_tool(platform, which) is not None


def _media_patterns(media_exts: Sequence[str]) -> str:
    return " ".join(f"*{ext}" for ext in sorted(media_exts))


def build_files_command(
    platform: str, which: WhichFn = shutil.which, media_exts: Sequence[str] = (), env: Optional[Mapping[str, str]] = None
) -> Optional[list[str]]:
    """Command for a multi-select file picker that prints one path per line."""
    tool = dialog_tool(platform, which, env)
    if tool == "osascript":
        script = (
            "activate\n"
            f"set picked to choose file with prompt {_as_quote(FILES_PROMPT)} with multiple selections allowed\n"
            'set out to ""\n'
            "repeat with i from 1 to count of picked\n"
            "set out to out & POSIX path of (item i of picked) & linefeed\n"
            "end repeat\n"
            "return out"
        )
        return ["osascript", "-e", script]
    if tool == "zenity":
        cmd = ["zenity", "--file-selection", "--multiple", "--separator=\n", f"--title={FILES_PROMPT}"]
        if media_exts:
            cmd.append(f"--file-filter=Audio and video | {_media_patterns(media_exts)}")
            cmd.append("--file-filter=All files | *")
        return cmd
    if tool == "kdialog":
        cmd = ["kdialog", "--title", FILES_PROMPT, "--getopenfilename", str(Path.home())]
        if media_exts:
            cmd.append(f"{_media_patterns(media_exts)}|Audio and video")
        return cmd + ["--multiple", "--separate-output"]
    return None


def build_folder_command(
    platform: str, which: WhichFn = shutil.which, initial: Optional[str] = None, env: Optional[Mapping[str, str]] = None
) -> Optional[list[str]]:
    """Command for a folder picker that prints the chosen folder path."""
    tool = dialog_tool(platform, which, env)
    if tool == "osascript":
        default = f" default location (POSIX file {_as_quote(initial)})" if initial else ""
        script = (
            "activate\n"
            f"return POSIX path of (choose folder with prompt {_as_quote(FOLDER_PROMPT)}{default})"
        )
        return ["osascript", "-e", script]
    if tool == "zenity":
        cmd = ["zenity", "--file-selection", "--directory", f"--title={FOLDER_PROMPT}"]
        if initial:
            cmd.append(f"--filename={initial.rstrip('/')}/")
        return cmd
    if tool == "kdialog":
        return ["kdialog", "--title", FOLDER_PROMPT, "--getexistingdirectory", initial or str(Path.home())]
    return None


def build_model_command(
    platform: str, which: WhichFn = shutil.which, env: Optional[Mapping[str, str]] = None
) -> Optional[list[str]]:
    """Command for a single-file picker for a .gguf model (filtered where the tool supports it)."""
    tool = dialog_tool(platform, which, env)
    if tool == "osascript":
        # No type filter: .gguf has no registered UTI, so filtering would hide the files.
        script = f"activate\nreturn POSIX path of (choose file with prompt {_as_quote(MODEL_PROMPT)})"
        return ["osascript", "-e", script]
    if tool == "zenity":
        return [
            "zenity", "--file-selection", f"--title={MODEL_PROMPT}",
            "--file-filter=GGUF models | *.gguf", "--file-filter=All files | *",
        ]
    if tool == "kdialog":
        return ["kdialog", "--title", MODEL_PROMPT, "--getopenfilename", str(Path.home()), "*.gguf|GGUF models"]
    return None


def is_cancel(cmd: Sequence[str], returncode: int, stderr: str) -> bool:
    """True if a picker's exit status means the user pressed Cancel."""
    if returncode == 0:
        return False
    if cmd and cmd[0] == "osascript":
        return "-128" in stderr or "User canceled" in stderr or "User cancelled" in stderr
    return returncode == 1  # zenity / kdialog


def parse_paths(stdout: str) -> list[str]:
    """Split picker output into non-empty paths (trailing slashes on folders removed)."""
    out = []
    for line in stdout.splitlines():
        line = line.strip("\r")
        if line.strip():
            out.append(line.rstrip("/") if len(line) > 1 else line)
    return out


def run_dialog(cmd: Sequence[str]) -> list[str]:
    """Run a picker command; return chosen paths ([] if cancelled). Raises DialogError on failure."""
    try:
        proc = subprocess.run(list(cmd), capture_output=True, text=True, check=False)
    except OSError as exc:
        raise DialogError(f"Could not open the file dialog: {exc}") from exc
    if is_cancel(cmd, proc.returncode, proc.stderr):
        return []
    if proc.returncode != 0:
        detail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else f"exit code {proc.returncode}"
        raise DialogError(f"The file dialog failed: {detail}")
    return parse_paths(proc.stdout)


def build_open_command(platform: str, path: Path, which: WhichFn = shutil.which) -> Optional[list[str]]:
    """Command that shows ``path`` in the file manager (a file is revealed in its folder)."""
    if platform == "darwin":
        return ["open", "-R", str(path)] if path.is_file() else ["open", str(path)]
    target = path if path.is_dir() else path.parent
    if which("xdg-open"):
        return ["xdg-open", str(target)]
    if which("gio"):
        return ["gio", "open", str(target)]
    return None


def open_in_file_manager(path: Path, platform: str = sys.platform) -> None:
    """Open a folder (or the folder containing a file) in Finder / the desktop file manager."""
    if platform == "win32":
        target = path if path.is_dir() else path.parent
        os.startfile(str(target))  # type: ignore[attr-defined]
        return
    cmd = build_open_command(platform, path)
    if cmd is None:
        raise DialogError("No way to open folders found (install xdg-utils).")
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise DialogError(f"Could not open the folder: {exc}") from exc
