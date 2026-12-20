"""Unit tests for parakeet_batch.ui.dialogs (pure command builders; nothing is ever shown)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from parakeet_batch.ui import dialogs

EXTS = [".mp3", ".mp4", ".wav"]
DISPLAY = {"DISPLAY": ":0"}


def _which(*available: str):
    return lambda tool: f"/usr/bin/{tool}" if tool in available else None


def test_dialog_tool_selection() -> None:
    assert dialogs.dialog_tool("darwin", _which("osascript")) == "osascript"
    assert dialogs.dialog_tool("darwin", _which()) is None
    assert dialogs.dialog_tool("linux", _which("zenity", "kdialog"), DISPLAY) == "zenity"
    assert dialogs.dialog_tool("linux", _which("kdialog"), {"WAYLAND_DISPLAY": "wayland-0"}) == "kdialog"
    assert dialogs.dialog_tool("linux", _which("zenity"), {}) is None  # no graphical session
    assert dialogs.dialog_tool("linux", _which(), DISPLAY) is None
    assert dialogs.dialog_tool("win32", _which("zenity", "osascript"), DISPLAY) is None


def test_dialogs_available_uses_environment(monkeypatch) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert dialogs.dialogs_available("linux", _which("zenity")) is False
    monkeypatch.setenv("DISPLAY", ":1")
    assert dialogs.dialogs_available("linux", _which("zenity")) is True
    assert dialogs.dialogs_available("darwin", _which("osascript")) is True


def test_files_command_darwin() -> None:
    cmd = dialogs.build_files_command("darwin", _which("osascript"), media_exts=EXTS)
    assert cmd is not None and cmd[:2] == ["osascript", "-e"]
    script = cmd[2]
    assert "choose file" in script
    assert "with multiple selections allowed" in script
    assert "POSIX path" in script
    assert dialogs.FILES_PROMPT in script


def test_files_command_zenity_and_kdialog() -> None:
    z = dialogs.build_files_command("linux", _which("zenity"), media_exts=EXTS, env=DISPLAY)
    assert z is not None and z[0] == "zenity"
    assert "--file-selection" in z and "--multiple" in z and "--separator=\n" in z
    assert "--file-filter=Audio and video | *.mp3 *.mp4 *.wav" in z
    assert "--file-filter=All files | *" in z

    k = dialogs.build_files_command("linux", _which("kdialog"), media_exts=EXTS, env=DISPLAY)
    assert k is not None and k[0] == "kdialog"
    assert "--getopenfilename" in k
    assert "*.mp3 *.mp4 *.wav|Audio and video" in k
    assert k[-2:] == ["--multiple", "--separate-output"]


def test_commands_none_without_tool() -> None:
    assert dialogs.build_files_command("linux", _which(), media_exts=EXTS, env=DISPLAY) is None
    assert dialogs.build_folder_command("linux", _which("zenity"), env={}) is None
    assert dialogs.build_model_command("win32", _which("zenity", "kdialog", "osascript"), env=DISPLAY) is None


def test_folder_command_variants() -> None:
    mac = dialogs.build_folder_command("darwin", _which("osascript"), initial='/Users/me/My "Docs"')
    assert mac is not None and "choose folder" in mac[2]
    assert 'default location (POSIX file "/Users/me/My \\"Docs\\"")' in mac[2]
    mac_plain = dialogs.build_folder_command("darwin", _which("osascript"))
    assert mac_plain is not None and "default location" not in mac_plain[2]

    z = dialogs.build_folder_command("linux", _which("zenity"), initial="/home/me/out/", env=DISPLAY)
    assert z is not None and "--directory" in z and "--filename=/home/me/out/" in z

    k = dialogs.build_folder_command("linux", _which("kdialog"), initial="/home/me/out", env=DISPLAY)
    assert k is not None and k[-2:] == ["--getexistingdirectory", "/home/me/out"]


def test_model_command_variants() -> None:
    mac = dialogs.build_model_command("darwin", _which("osascript"))
    assert mac is not None and "choose file" in mac[2] and "multiple" not in mac[2]
    z = dialogs.build_model_command("linux", _which("zenity"), env=DISPLAY)
    assert z is not None and "--file-filter=GGUF models | *.gguf" in z and "--multiple" not in z
    k = dialogs.build_model_command("linux", _which("kdialog"), env=DISPLAY)
    assert k is not None and k[-1] == "*.gguf|GGUF models"


def test_is_cancel() -> None:
    osa = ["osascript", "-e", "x"]
    assert dialogs.is_cancel(osa, 1, "execution error: User canceled. (-128)") is True
    assert dialogs.is_cancel(osa, 1, "syntax error") is False
    assert dialogs.is_cancel(osa, 0, "") is False
    assert dialogs.is_cancel(["zenity"], 1, "") is True
    assert dialogs.is_cancel(["kdialog"], 1, "") is True
    assert dialogs.is_cancel(["zenity"], 255, "Gtk-WARNING cannot open display") is False


def test_parse_paths_multi() -> None:
    out = "/Users/me/a b.mp3\n/Users/me/c.mp4\r\n\n/Users/me/folder/\n/\n"
    assert dialogs.parse_paths(out) == ["/Users/me/a b.mp3", "/Users/me/c.mp4", "/Users/me/folder", "/"]
    assert dialogs.parse_paths("") == []
    assert dialogs.parse_paths("\n\n") == []


class _Proc:
    def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_run_dialog_success_cancel_and_failure(monkeypatch) -> None:
    results = {
        "ok": _Proc(0, "/a/one.mp3\n/a/two.wav\n"),
        "cancel": _Proc(1, "", "execution error: User canceled. (-128)"),
        "fail": _Proc(1, "", "line1\n0:1: syntax error: broken (-2741)"),
    }
    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        assert kw.get("capture_output") is True
        return results[cmd[-1]]

    monkeypatch.setattr(dialogs.subprocess, "run", fake_run)
    assert dialogs.run_dialog(["osascript", "-e", "ok"]) == ["/a/one.mp3", "/a/two.wav"]
    assert dialogs.run_dialog(["osascript", "-e", "cancel"]) == []
    with pytest.raises(dialogs.DialogError, match="syntax error: broken"):
        dialogs.run_dialog(["osascript", "-e", "fail"])
    assert len(seen) == 3


def test_run_dialog_missing_tool(monkeypatch) -> None:
    def boom(cmd, **kw):
        raise FileNotFoundError(2, "No such file", cmd[0])

    monkeypatch.setattr(dialogs.subprocess, "run", boom)
    with pytest.raises(dialogs.DialogError, match="Could not open the file dialog"):
        dialogs.run_dialog(["zenity", "--file-selection"])


def test_build_open_command(tmp_path: Path) -> None:
    f = tmp_path / "talk.txt"
    f.write_text("x")
    assert dialogs.build_open_command("darwin", tmp_path) == ["open", str(tmp_path)]
    assert dialogs.build_open_command("darwin", f) == ["open", "-R", str(f)]
    assert dialogs.build_open_command("linux", f, _which("xdg-open")) == ["xdg-open", str(tmp_path)]
    assert dialogs.build_open_command("linux", tmp_path, _which("gio")) == ["gio", "open", str(tmp_path)]
    assert dialogs.build_open_command("linux", tmp_path, _which()) is None


def test_open_in_file_manager_uses_popen(tmp_path: Path, monkeypatch) -> None:
    launched: list[list[str]] = []
    monkeypatch.setattr(dialogs.subprocess, "Popen", lambda cmd, **kw: launched.append(cmd))
    dialogs.open_in_file_manager(tmp_path, "darwin")
    assert launched == [["open", str(tmp_path)]]

    monkeypatch.setattr(dialogs, "build_open_command", lambda platform, path: None)
    with pytest.raises(dialogs.DialogError, match="xdg-utils"):
        dialogs.open_in_file_manager(tmp_path, "linux")


def test_subprocess_module_is_the_real_one() -> None:
    # Guard: the monkeypatches above target dialogs.subprocess, which must be the stdlib module.
    assert dialogs.subprocess is subprocess
