"""Tests for parakeet_batch.fetch_engine."""

from __future__ import annotations

import hashlib
import io
import os
import stat
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from parakeet_batch import fetch_engine as fe


def _make_archive(
    dest: Path,
    entries: list[tuple[str, bytes | str, str]],
) -> tuple[str, int]:
    """Build a .tar.gz archive from (name, payload_or_linktarget, kind) tuples."""
    with tarfile.open(dest, mode="w:gz") as tf:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name=name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                tf.addfile(info)
            elif kind == "file":
                assert isinstance(data, bytes)
                info.type = tarfile.REGTYPE
                info.size = len(data)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
            elif kind == "symlink":
                assert isinstance(data, str)
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tf.addfile(info)
            elif kind == "hardlink":
                assert isinstance(data, str)
                info.type = tarfile.LNKTYPE
                info.linkname = data
                tf.addfile(info)
            elif kind == "fifo":
                info.type = tarfile.FIFOTYPE
                tf.addfile(info)
            else:
                raise ValueError(f"unknown kind: {kind}")
    raw = dest.read_bytes()
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _valid_archive(dest: Path) -> tuple[str, int]:
    return _make_archive(
        dest,
        [
            ("transcribe-native-0.6.0-macos-arm64-metal", "", "dir"),
            ("transcribe-native-0.6.0-macos-arm64-metal/libtranscribe.dylib", b"LIB", "file"),
            ("transcribe-native-0.6.0-macos-arm64-metal/libggml.1.dylib", b"GGML", "file"),
            ("transcribe-native-0.6.0-macos-arm64-metal/contract.json", b'{"version":"0.6.0"}', "file"),
            ("transcribe-native-0.6.0-macos-arm64-metal/libggml.dylib", "libggml.1.dylib", "symlink"),
        ],
    )


def test_detect_platform_mappings_and_unsupported() -> None:
    assert fe.detect_platform("Darwin", "arm64") == "macos-arm64-metal"
    assert fe.detect_platform("Darwin", "x86_64") == "macos-x86_64-cpu"
    assert fe.detect_platform("Linux", "x86_64") == "linux-x86_64-cpu-vulkan"
    assert fe.detect_platform("Linux", "aarch64") == "linux-aarch64-cpu-vulkan"
    assert fe.detect_platform("Windows", "AMD64") == "windows-x86_64-cpu-vulkan"
    with pytest.raises(fe.UnsupportedPlatformError):
        fe.detect_platform("Linux", "riscv64")


def test_resolve_asset_and_url() -> None:
    asset = fe.resolve_asset(version="0.6.0", platform_key="macos-arm64-metal")
    assert asset.platform == "macos-arm64-metal"
    assert len(asset.sha256) == 64
    assert asset.size > 0
    url = fe.asset_url(asset, version="0.6.0")
    assert url.endswith("/v0.6.0/transcribe-native-0.6.0-macos-arm64-metal.tar.gz")
    with pytest.raises(fe.FetchEngineError):
        fe.resolve_asset(version="9.9.9", platform_key="macos-arm64-metal")
    with pytest.raises(fe.UnsupportedPlatformError):
        fe.resolve_asset(version="0.6.0", platform_key="beos-ppc")


def test_verify_archive_checks_size_and_sha256(tmp_path: Path) -> None:
    archive = tmp_path / "pkg.tar.gz"
    sha, size = _valid_archive(archive)
    fe.verify_archive(archive, sha, size)
    with pytest.raises(fe.ChecksumError, match="size mismatch"):
        fe.verify_archive(archive, sha, size + 1)
    with pytest.raises(fe.ChecksumError, match="SHA-256 mismatch"):
        fe.verify_archive(archive, "0" * 64, size)


def test_safe_extract_strips_wrapper_and_sets_exec_bits(tmp_path: Path) -> None:
    archive = tmp_path / "ok.tar.gz"
    _valid_archive(archive)
    stage = tmp_path / "stage"
    fe.safe_extract_tar_gz(archive, stage)
    lib = stage / "libtranscribe.dylib"
    assert lib.read_bytes() == b"LIB"
    assert (stage / "contract.json").is_file()
    assert (stage / "libggml.dylib").is_symlink()
    if os.name != "nt":
        assert stat.S_IMODE(lib.stat().st_mode) & 0o111


@pytest.mark.parametrize(
    "entries",
    [
        [("../escape.so", b"bad", "file")],
        [("/etc/passwd", b"bad", "file")],
        [("dir\\evil.so", b"bad", "file")],
        [("C:evil.dll", b"bad", "file")],
        [("wrap/link", "../../outside", "symlink")],
        [("wrap/a", b"ok", "file"), ("wrap/h", "../outside", "hardlink")],
        [("wrap/pipe", "", "fifo")],
    ],
)
def test_safe_extract_blocks_unsafe_archives(tmp_path: Path, entries) -> None:
    archive = tmp_path / "bad.tar.gz"
    _make_archive(archive, entries)
    with pytest.raises(fe.UnsafeArchiveError):
        fe.safe_extract_tar_gz(archive, tmp_path / "stage")


def test_fetch_engine_from_file_backup_and_dry_run(tmp_path: Path, capsys) -> None:
    archive = tmp_path / "archive.tar.gz"
    sha, size = _valid_archive(archive)
    releases = {"0.6.0": {"macos-arm64-metal": fe.ReleaseAsset("macos-arm64-metal", sha, size)}}
    dest = tmp_path / "_native"

    installed, backup = fe.fetch_engine(
        dest=dest,
        version="0.6.0",
        platform_key="macos-arm64-metal",
        from_file=archive,
        releases=releases,
    )
    assert installed == dest.resolve() / "libtranscribe.dylib"
    assert installed.is_file()
    assert backup is None

    with pytest.raises(fe.ExistingEngineError):
        fe.fetch_engine(
            dest=dest,
            version="0.6.0",
            platform_key="macos-arm64-metal",
            from_file=archive,
            releases=releases,
        )

    installed2, backup2 = fe.fetch_engine(
        dest=dest,
        version="0.6.0",
        platform_key="macos-arm64-metal",
        from_file=archive,
        force=True,
        releases=releases,
    )
    assert installed2.is_file()
    assert backup2 is not None and (backup2 / "libtranscribe.dylib").is_file()

    assert fe.main(["--print-url", "--platform", "macos-arm64-metal"]) == 0
    assert "transcribe-native-0.6.0-macos-arm64-metal.tar.gz" in capsys.readouterr().out

    fresh_dest = tmp_path / "fresh_native"
    assert fe.main(["--dry-run", "--dest", str(fresh_dest), "--platform", "macos-arm64-metal"]) == 0
    assert not fresh_dest.exists()
    out = capsys.readouterr().out
    assert "Version:" in out and "SHA-256:" in out


def test_fetch_engine_over_local_mock_http(tmp_path: Path) -> None:
    archive = tmp_path / "transcribe-native-0.6.0-macos-arm64-metal.tar.gz"
    sha, size = _valid_archive(archive)
    payload = archive.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if self.path == "/v0.6.0/transcribe-native-0.6.0-macos-arm64-metal.tar.gz":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        releases = {"0.6.0": {"macos-arm64-metal": fe.ReleaseAsset("macos-arm64-metal", sha, size)}}
        dest = tmp_path / "_native"
        lib, backup = fe.fetch_engine(
            dest=dest,
            version="0.6.0",
            platform_key="macos-arm64-metal",
            base_url=f"http://127.0.0.1:{port}",
            releases=releases,
        )
        assert lib.is_file() and lib.read_bytes() == b"LIB"
        assert backup is None
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)
