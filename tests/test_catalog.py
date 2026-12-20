"""Tests for parakeet_batch.catalog (mock HTTP server only; no large downloads)."""

from __future__ import annotations

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from parakeet_batch import catalog


def _tiny_gguf_bytes(arch: str = "parakeet", name: str = "Tiny") -> bytes:
    def s(text: str) -> bytes:
        raw = text.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    kvs = [("general.architecture", arch), ("general.name", name)]
    buf = bytearray(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)))
    for key, val in kvs:
        buf += s(key) + struct.pack("<I", 8) + s(val)
    buf += b"padding" * 32
    return bytes(buf)


class _RangeServer:
    def __init__(self, files: dict[str, bytes], *, ignore_range: bool = False, truncate_to: int | None = None) -> None:
        self.files = files
        self.ignore_range = ignore_range
        self.truncate_to = truncate_to
        self.requests: list[tuple[str, str | None]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                rng = self.headers.get("Range")
                outer.requests.append((self.path, rng))
                name = self.path.lstrip("/")
                data = outer.files.get(name)
                if data is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                total = len(data)
                if rng and not outer.ignore_range and rng.startswith("bytes="):
                    start = int(rng[len("bytes="):].split("-", 1)[0])
                    if start >= total:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    chunk = data[start:]
                    body = chunk[: outer.truncate_to] if outer.truncate_to is not None else chunk
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                body = data[: outer.truncate_to] if outer.truncate_to is not None else data
                self.send_response(200)
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self._thread.join(5)


def test_catalog_entries_and_match() -> None:
    assert len(catalog.CATALOG) >= 4
    rec = [m for m in catalog.CATALOG if m.recommended]
    assert len(rec) == 1 and rec[0].id == catalog.DEFAULT_MODEL_ID
    assert catalog.match_catalog_id(Path("/anywhere/parakeet-unified-en-0.6b-q8_0.gguf")) == catalog.DEFAULT_MODEL_ID
    assert catalog.match_catalog_id(Path("/anywhere/custom.gguf")) is None
    assert "huggingface.co/" in rec[0].download_url()


def test_download_fresh_and_resume_with_range(tmp_path: Path) -> None:
    payload = _tiny_gguf_bytes()
    entry = catalog.CatalogModel(
        id="tiny-test",
        name="Tiny Test",
        architecture="parakeet",
        languages="en",
        description="test",
        repo="example/tiny",
        filename="tiny.gguf",
        size_bytes=len(payload),
    )
    server = _RangeServer({"tiny.gguf": payload})
    try:
        dest = tmp_path / "models"
        progress: list[tuple[int, int, int]] = []
        states: list[str] = []
        out = catalog.download_model(
            entry,
            dest_dir=dest,
            base_url=server.base_url,
            on_progress=lambda done, total, _bps, _eta, resumed: progress.append((done, total, resumed)),
            on_state=states.append,
        )
        assert out == dest / "tiny.gguf"
        assert out.read_bytes() == payload
        assert not (dest / "tiny.gguf.part").exists()
        assert states == ["downloading", "verifying"]
        assert progress[-1] == (len(payload), len(payload), 0)

        # Resume from a partial file using HTTP 206.
        dest2 = tmp_path / "models_resume"
        dest2.mkdir()
        split = 40
        (dest2 / "tiny.gguf.part").write_bytes(payload[:split])
        resumed_values: list[int] = []
        out2 = catalog.download_model(
            entry,
            dest_dir=dest2,
            base_url=server.base_url,
            on_progress=lambda _d, _t, _bps, _eta, resumed: resumed_values.append(resumed),
        )
        assert out2.read_bytes() == payload
        assert server.requests[-1][1] == f"bytes={split}-"
        assert resumed_values[0] == split
    finally:
        server.close()


def test_download_ignores_range_and_recovers_from_416(tmp_path: Path) -> None:
    payload = _tiny_gguf_bytes()
    entry = catalog.CatalogModel(
        id="tiny-test",
        name="Tiny Test",
        architecture="parakeet",
        languages="en",
        description="test",
        repo="example/tiny",
        filename="tiny.gguf",
        size_bytes=len(payload),
    )
    server = _RangeServer({"tiny.gguf": payload}, ignore_range=True)
    try:
        dest = tmp_path / "ignore_range"
        dest.mkdir()
        (dest / "tiny.gguf.part").write_bytes(b"stale-prefix")
        out = catalog.download_model(entry, dest_dir=dest, base_url=server.base_url)
        assert out.read_bytes() == payload
    finally:
        server.close()

    server416 = _RangeServer({"tiny.gguf": payload})
    try:
        dest2 = tmp_path / "recover_416"
        dest2.mkdir()
        (dest2 / "tiny.gguf.part").write_bytes(b"X" * (len(payload) + 100))
        out2 = catalog.download_model(entry, dest_dir=dest2, base_url=server416.base_url)
        assert out2.read_bytes() == payload
        assert len(server416.requests) == 2
        assert server416.requests[1][1] is None
    finally:
        server416.close()


def test_download_rejects_non_gguf_and_keeps_partial_on_truncation(tmp_path: Path) -> None:
    bad_entry = catalog.CatalogModel(
        id="bad",
        name="Bad",
        architecture="parakeet",
        languages="en",
        description="bad",
        repo="example/bad",
        filename="bad.gguf",
        size_bytes=16,
    )
    server_bad = _RangeServer({"bad.gguf": b"NOT_GGUF_DATA_123456"})
    try:
        dest = tmp_path / "bad_dest"
        with pytest.raises(catalog.DownloadError, match="not a valid GGUF"):
            catalog.download_model(bad_entry, dest_dir=dest, base_url=server_bad.base_url)
        assert not (dest / "bad.gguf").exists()
        assert not (dest / "bad.gguf.part").exists()
    finally:
        server_bad.close()

    payload = _tiny_gguf_bytes()
    trunc_entry = catalog.CatalogModel(
        id="trunc",
        name="Trunc",
        architecture="parakeet",
        languages="en",
        description="trunc",
        repo="example/trunc",
        filename="trunc.gguf",
        size_bytes=len(payload),
    )
    server_trunc = _RangeServer({"trunc.gguf": payload}, truncate_to=25)
    try:
        dest2 = tmp_path / "trunc_dest"
        with pytest.raises(catalog.DownloadError, match="ended early"):
            catalog.download_model(trunc_entry, dest_dir=dest2, base_url=server_trunc.base_url)
        assert not (dest2 / "trunc.gguf").exists()
        assert (dest2 / "trunc.gguf.part").stat().st_size == 25
    finally:
        server_trunc.close()


def test_download_network_error_and_cancel(tmp_path: Path) -> None:
    payload = _tiny_gguf_bytes()
    entry = catalog.CatalogModel(
        id="tiny",
        name="Tiny",
        architecture="parakeet",
        languages="en",
        description="tiny",
        repo="example/tiny",
        filename="tiny.gguf",
        size_bytes=len(payload),
    )
    # Closed local port -> connection refused (no internet needed).
    srv = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    dead_port = srv.server_address[1]
    srv.server_close()
    with pytest.raises(catalog.DownloadError, match="No network connection"):
        catalog.download_model(entry, dest_dir=tmp_path / "net", base_url=f"http://127.0.0.1:{dead_port}")

    server = _RangeServer({"tiny.gguf": payload})
    try:
        cancel = threading.Event()
        cancel.set()
        dest = tmp_path / "cancel"
        with pytest.raises(catalog.DownloadCancelled):
            catalog.download_model(
                entry,
                dest_dir=dest,
                base_url=server.base_url,
                cancel_event=cancel,
            )
        assert not (dest / "tiny.gguf").exists()
        assert not (dest / "tiny.gguf.part").exists()
    finally:
        server.close()


def test_catalog_cli_list_and_download_set_default(tmp_path: Path, monkeypatch, capsys) -> None:
    cfg = tmp_path / "config.json"
    models_dir = tmp_path / "models"
    monkeypatch.setenv("PARAKEET_BATCH_CONFIG", str(cfg))
    monkeypatch.setenv("PARAKEET_MODELS_DIR", str(models_dir))

    assert catalog.main(["--list"]) == 0
    listed = capsys.readouterr().out
    assert catalog.DEFAULT_MODEL_ID in listed

    default_entry = catalog.get_catalog_model(catalog.DEFAULT_MODEL_ID)
    assert default_entry is not None
    payload = _tiny_gguf_bytes()
    server = _RangeServer({default_entry.filename: payload})
    try:
        rc = catalog.main([
            catalog.DEFAULT_MODEL_ID,
            "--dir",
            str(models_dir),
            "--base-url",
            server.base_url,
            "--set-default",
        ])
        assert rc == 0
        out = Path(capsys.readouterr().out.strip())
        assert out == models_dir / default_entry.filename
        assert out.read_bytes() == payload
        saved_cfg = json.loads(cfg.read_text(encoding="utf-8"))
        assert saved_cfg["model_path"] == str(out.resolve())
    finally:
        server.close()
