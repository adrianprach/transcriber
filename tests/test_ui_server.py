"""HTTP-level tests for the local web UI (real server on 127.0.0.1:0, fake engine, isolated config)."""

from __future__ import annotations

import json
import struct
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Optional

import pytest

from parakeet_batch import cli
from parakeet_batch.models import GgufModelInfo
from parakeet_batch.ui import dialogs
from parakeet_batch.ui import server as ui_server
from parakeet_batch.ui.jobs import JobManager

TOKEN = "test-token-123"


# ----------------------------------------------------------------------------- helpers


def _gguf(path: Path, arch: str = "parakeet", name: str = "Test Model") -> Path:
    """Write a minimal GGUF v3 header with general.architecture / general.name."""

    def s(text: str) -> bytes:
        raw = text.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    kvs = [("general.architecture", arch), ("general.name", name)]
    buf = bytearray(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)))
    for key, val in kvs:
        buf += s(key) + struct.pack("<I", 8) + s(val)
    path.write_bytes(bytes(buf))
    return path


class Client:
    def __init__(self, srv: ui_server.UIServer) -> None:
        self.srv = srv

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        token: Optional[str] = TOKEN,
        raw: Optional[bytes] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, dict[str, str], bytes]:
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        req = urllib.request.Request(self.srv.base_url + path, data=data, method=method)
        if token is not None:
            req.add_header(ui_server.TOKEN_HEADER, token)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def json(self, method: str, path: str, body: Any = None, **kw) -> tuple[int, Any]:
        status, _headers, data = self.request(method, path, body, **kw)
        return status, json.loads(data.decode("utf-8")) if data else None

    def get(self, path: str, **kw) -> tuple[int, Any]:
        return self.json("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw) -> tuple[int, Any]:
        return self.json("POST", path, body if body is not None else {}, **kw)

    def upload(self, name: str, content: bytes) -> tuple[int, Any]:
        q = urllib.parse.quote(name, safe="")
        return self.json("POST", f"/api/upload?name={q}", raw=content,
                         headers={"Content-Type": "application/octet-stream"})

    def wait_jobs(self, timeout: float = 5.0) -> list[dict[str, Any]]:
        assert self.srv.app.jobs.wait_idle(timeout)
        status, data = self.get("/api/jobs")
        assert status == 200
        return data["jobs"]


class FakeTranscriber:
    """Stands in for cli.transcribe_one: writes the outputs with the CLI's naming."""

    def __init__(self) -> None:
        self.calls: list[tuple[Path, cli.RunOptions]] = []
        self.existed_during_job: list[bool] = []
        self.fail_with: Optional[str] = None
        self.gate: Optional[threading.Event] = None

    def __call__(self, engine, path: Path, opts: cli.RunOptions, on_progress=None) -> list[Path]:
        self.calls.append((path, opts))
        self.existed_during_job.append(path.is_file())
        if self.gate is not None:
            assert self.gate.wait(5)
        on_progress("decoding", 0.0)
        if self.fail_with is not None:
            raise RuntimeError(self.fail_with.format(path=path))
        on_progress("transcribing", 1.0)
        on_progress("writing", 1.0)
        outs = cli.output_paths_for(path, opts)
        outs[0].parent.mkdir(parents=True, exist_ok=True)
        for out in outs:
            out.write_text(f"hello from {path.name}\n", encoding="utf-8")
        return outs


@pytest.fixture
def env(tmp_path: Path, monkeypatch):
    """Isolated config/home, ffmpeg present, no real dialogs or file manager."""
    cfg = tmp_path / "config.json"
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PARAKEET_BATCH_CONFIG", str(cfg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(ui_server, "find_ffmpeg", lambda: sys.executable)
    monkeypatch.setattr(dialogs, "dialog_tool", lambda *a, **k: None)

    def no_dialog(cmd):
        raise AssertionError(f"a real dialog would have been opened: {cmd}")

    monkeypatch.setattr(dialogs, "run_dialog", no_dialog)
    opened: list[Path] = []
    monkeypatch.setattr(dialogs, "open_in_file_manager", lambda path, platform=None: opened.append(path))
    return {"cfg": cfg, "home": home, "opened": opened, "tmp": tmp_path}


@pytest.fixture
def make_server(env):
    servers: list[ui_server.UIServer] = []

    def make(
        *,
        discover=None,
        transcriber: Optional[FakeTranscriber] = None,
        platform: str = "darwin",
        models_dir: Optional[Path] = None,
        catalog_base_url: Optional[str] = None,
        engine_factory=None,
    ):
        transcriber = transcriber or FakeTranscriber()
        jm = JobManager(engine_factory=engine_factory or (lambda p: object()), transcribe_fn=transcriber)
        srv = ui_server.create_server(
            0,
            job_manager=jm,
            discover_models=discover or (lambda: []),
            config_path=env["cfg"],
            models_dir=models_dir or (env["tmp"] / "models"),
            catalog_base_url=catalog_base_url,
            upload_root=env["tmp"] / "uploads",
            token=TOKEN,
            platform=platform,
        )
        # Like srv.serve_in_background(), with a short poll interval so teardown is quick.
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(srv)
        return Client(srv), transcriber

    yield make
    for srv in servers:
        srv.close()


@pytest.fixture
def client(make_server) -> Client:
    return make_server()[0]


def test_serve_in_background_and_close(env) -> None:
    srv = ui_server.create_server(0, discover_models=lambda: [], config_path=env["cfg"],
                                  upload_root=env["tmp"] / "uploads", token=TOKEN)
    thread = srv.serve_in_background()
    try:
        assert Client(srv).get("/api/status")[0] == 200
    finally:
        srv.close()
    thread.join(5)
    assert not thread.is_alive()
    srv.close()  # idempotent


# ----------------------------------------------------------------------------- security + static


def test_token_required_for_api(client: Client) -> None:
    assert client.get("/api/status", token=None)[0] == 403
    status, data = client.get("/api/status", token="wrong")
    assert status == 403 and "token" in data["error"]
    assert client.get("/api/status")[0] == 200
    assert client.srv.url == f"http://127.0.0.1:{client.srv.port}/?t={TOKEN}"


def test_bad_host_rejected(client: Client) -> None:
    status, data = client.get("/api/status", headers={"Host": f"evil.example:{client.srv.port}"})
    assert status == 403 and data["error"] == "Forbidden host."
    status, _h, _b = client.request("GET", "/", token=None, headers={"Host": "attacker.test"})
    assert status == 403
    status, _h, _b = client.request("GET", "/", token=None, headers={"Host": f"localhost:{client.srv.port}"})
    assert status == 200


def test_static_files(client: Client) -> None:
    import re

    status, headers, body = client.request("GET", "/", token=None)
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    html = body.decode("utf-8")
    assert "<html" in html.lower() and "/assets/" in html

    js_refs = re.findall(r'src="(/assets/[^"]+\.js)"', html)
    css_refs = re.findall(r'href="(/assets/[^"]+\.css)"', html)
    assert js_refs and css_refs, html

    found_token_header = False
    for js_path in js_refs:
        status, headers, body = client.request("GET", js_path, token=None)
        assert status == 200 and headers["Content-Type"].startswith("text/javascript")
        if b"X-Parakeet-Token" in body:
            found_token_header = True
    assert found_token_header

    font_refs: list[str] = []
    for css_path in css_refs:
        status, headers, body = client.request("GET", css_path, token=None)
        assert status == 200 and headers["Content-Type"].startswith("text/css")
        font_refs.extend(re.findall(r"url\((/assets/[^)]+\.woff2)\)", body.decode("utf-8")))
    assert font_refs, "expected bundled local woff2 fonts in CSS"
    for font_path in font_refs:
        status, headers, body = client.request("GET", font_path, token=None)
        assert status == 200 and headers["Content-Type"] == "font/woff2"
        assert body[:4] == b"wOF2"

    for bad in ("/nope.html", "/server.py", "/static/app.js", "/assets/../server.py", "/..%2fserver.py"):
        assert client.request("GET", bad, token=None)[0] == 404, bad
    assert client.request("POST", "/", token=None, raw=b"")[0] == 405


def test_unknown_api_route_and_method(client: Client) -> None:
    assert client.get("/api/nope")[0] == 404
    assert client.post("/api/nope")[0] == 404
    assert client.request("DELETE", "/api/jobs")[0] == 405
    status, data = client.json("POST", "/api/settings", raw=b"{not json")
    assert status == 400 and "JSON" in data["error"]


# ----------------------------------------------------------------------------- status


def test_status_with_ffmpeg(client: Client, env) -> None:
    status, data = client.get("/api/status")
    assert status == 200
    assert data["ffmpeg"] == {"ok": True, "path": sys.executable}
    assert data["platform"] == "darwin"
    assert data["native_dialogs"] is False
    assert ".mp4" in data["media_exts"] and data["media_exts"] == sorted(data["media_exts"])
    assert data["default_output_dir"] == str(env["home"] / "Transcripts")
    assert data["settings"] == {
        "model_path": None,
        "output_dir": str(env["home"] / "Transcripts"),
        "formats": ["txt", "srt"],
    }
    assert isinstance(data["version"], str)


def test_status_without_ffmpeg(client: Client, monkeypatch) -> None:
    def missing() -> str:
        raise RuntimeError("ffmpeg not found")

    monkeypatch.setattr(ui_server, "find_ffmpeg", missing)
    status, data = client.get("/api/status")
    assert status == 200
    ff = data["ffmpeg"]
    assert ff["ok"] is False
    assert "ffmpeg" in ff["message"]
    assert ff["install"] == "brew install ffmpeg"  # server platform is darwin (process platform decides hint)


def test_ffmpeg_install_hints() -> None:
    assert ui_server.ffmpeg_install_hint("darwin") == "brew install ffmpeg"
    assert "apt install ffmpeg" in ui_server.ffmpeg_install_hint("linux")
    assert "dnf install ffmpeg" in ui_server.ffmpeg_install_hint("linux")
    assert ui_server.ffmpeg_install_hint("win32") == "winget install ffmpeg"


# ----------------------------------------------------------------------------- models


def _info(path: Path, *, is_asr: bool = True, arch: str = "parakeet", name: str = "M") -> GgufModelInfo:
    return GgufModelInfo(path=path, size_bytes=640 * 1024 * 1024, architecture=arch, name=name,
                         variant=None, is_asr=is_asr)


def test_models_list_default_first_and_refresh(make_server, env) -> None:
    tmp = env["tmp"]
    saved = _gguf(tmp / "saved.gguf", name="Saved Model")
    env["cfg"].write_text(json.dumps({"model_path": str(saved)}), encoding="utf-8")
    discovered = [
        _info(tmp / "other.gguf", name="Other"),
        _info(tmp / "vad.gguf", is_asr=False, arch="silero_vad"),
        _info(saved, name="Saved Model"),  # duplicates of the default are not repeated
    ]
    calls: list[int] = []

    def discover():
        calls.append(1)
        return discovered

    client, _ = make_server(discover=discover)
    status, data = client.get("/api/models")
    assert status == 200
    assert data["default"] == str(saved)
    files = [m["file"] for m in data["models"]]
    assert files == ["saved.gguf", "other.gguf"]  # default first, non-ASR hidden
    first, second = data["models"]
    assert first["is_default"] is True and second["is_default"] is False
    assert first["name"] == "Saved Model" and first["architecture"] == "parakeet" and first["is_asr"] is True
    assert second["size"] == "640 MB" and second["size_bytes"] == 640 * 1024 * 1024

    client.get("/api/models")
    assert len(calls) == 1  # cached
    client.get("/api/models?refresh=1")
    assert len(calls) == 2


def test_models_select_saves_default(client: Client, env) -> None:
    model = _gguf(env["tmp"] / "pick me.gguf", name="Picked")
    status, data = client.post("/api/models/select", {"path": str(model), "save_default": True})
    assert status == 200, data
    assert data["warning"] is None
    assert data["model"]["path"] == str(model) and data["model"]["is_default"] is True
    cfg = json.loads(env["cfg"].read_text(encoding="utf-8"))
    assert cfg["model_path"] == str(model.resolve())

    # The picked model now shows up in the list (even though discovery found nothing).
    _, listing = client.get("/api/models")
    assert [m["path"] for m in listing["models"]] == [str(model)]
    _, st = client.get("/api/status")
    assert st["settings"]["model_path"] == str(model)


def test_models_select_without_saving_and_non_asr_warning(client: Client, env) -> None:
    vad = _gguf(env["tmp"] / "vad.gguf", arch="silero_vad")
    status, data = client.post("/api/models/select", {"path": str(vad)})
    assert status == 200
    assert data["warning"] and "speech-recognition" in data["warning"]
    assert data["model"]["is_default"] is False
    assert not env["cfg"].exists()


def test_models_select_errors(client: Client, env) -> None:
    not_gguf = env["tmp"] / "fake.gguf"
    not_gguf.write_bytes(b"PK\x03\x04 not a model")
    status, data = client.post("/api/models/select", {"path": str(not_gguf), "save_default": True})
    assert status == 400 and "not a GGUF" in data["error"]
    status, data = client.post("/api/models/select", {"path": str(env["tmp"] / "missing.gguf")})
    assert status == 404 and "not found" in data["error"]
    assert client.post("/api/models/select", {"path": "relative.gguf"})[0] == 400
    assert client.post("/api/models/select", {})[0] == 400
    assert not env["cfg"].exists()


# ----------------------------------------------------------------------------- settings


def test_settings_round_trip(client: Client, env) -> None:
    out = env["tmp"] / "my transcripts"
    status, data = client.post("/api/settings", {"output_dir": str(out), "formats": ["JSON", "txt", "json"]})
    assert status == 200
    assert data["settings"]["output_dir"] == str(out)
    assert data["settings"]["formats"] == ["json", "txt"]
    cfg = json.loads(env["cfg"].read_text(encoding="utf-8"))
    assert cfg["ui_output_dir"] == str(out) and cfg["ui_formats"] == ["json", "txt"]
    assert not out.exists()  # remembered, not created

    _, st = client.get("/api/status")
    assert st["settings"]["output_dir"] == str(out) and st["settings"]["formats"] == ["json", "txt"]

    # Partial update keeps the other key; "~" is expanded.
    _, data = client.post("/api/settings", {"output_dir": "~/Elsewhere"})
    assert data["settings"]["output_dir"] == str(env["home"] / "Elsewhere")
    assert data["settings"]["formats"] == ["json", "txt"]


def test_settings_validation(client: Client, env) -> None:
    status, data = client.post("/api/settings", {"formats": ["txt", "vtt"]})
    assert status == 400 and "vtt" in data["error"]
    assert client.post("/api/settings", {"formats": []})[0] == 400
    assert client.post("/api/settings", {"formats": 3})[0] == 400
    assert client.post("/api/settings", {"output_dir": "relative/dir"})[0] == 400
    assert client.post("/api/settings", {"output_dir": ""})[0] == 400
    assert not env["cfg"].exists()


def test_corrupt_saved_formats_fall_back_to_default(client: Client, env) -> None:
    env["cfg"].write_text(json.dumps({"ui_formats": ["vtt"], "ui_output_dir": "  "}), encoding="utf-8")
    _, st = client.get("/api/status")
    assert st["settings"]["formats"] == ["txt", "srt"]
    assert st["settings"]["output_dir"] == str(env["home"] / "Transcripts")


# ----------------------------------------------------------------------------- uploads


def test_upload_sanitises_filename(client: Client, env) -> None:
    status, data = client.upload("../../x.mp4", b"video bytes")
    assert status == 200, data
    assert data["name"] == "x.mp4" and data["size_bytes"] == len(b"video bytes")
    stored = client.srv.app.uploads.peek(data["upload_id"])
    assert stored is not None
    assert stored.parent.parent == env["tmp"] / "uploads"
    assert stored.read_bytes() == b"video bytes"
    assert not (env["tmp"] / "x.mp4").exists()

    status, data = client.upload("C:\\Users\\me\\..\\talk.M4A", b"a")
    assert status == 200 and data["name"] == "talk.M4A"


def test_upload_rejects_bad_names(client: Client, env) -> None:
    status, data = client.upload("notes.txt", b"hello")
    assert status == 400 and "not a supported audio or video file" in data["error"]
    assert client.upload("../..", b"x")[0] == 400
    assert client.upload("", b"x")[0] == 400
    assert not list((env["tmp"] / "uploads").glob("*/*")) if (env["tmp"] / "uploads").exists() else True


def test_sanitize_filename_unit() -> None:
    assert ui_server.sanitize_filename("../../x.mp4") == "x.mp4"
    assert ui_server.sanitize_filename("a\x00b\nc.wav") == "abc.wav"
    assert ui_server.sanitize_filename("..hidden.mp3") == "hidden.mp3"
    assert ui_server.sanitize_filename("/") == ""
    long = ui_server.sanitize_filename("a" * 300 + ".flac")
    assert len(long) == 200 and long.endswith(".flac")
    wide = ui_server.sanitize_filename("会議" * 100 + ".m4a")  # 600+ bytes in UTF-8
    assert wide.endswith(".m4a") and len(wide.encode("utf-8")) <= 200
    assert ui_server.sanitize_filename("x" + "." + "a" * 300) == ""


def test_upload_long_unicode_name(client: Client) -> None:
    status, data = client.upload("会議の録音" * 40 + ".mp3", b"x")
    assert status == 200, data
    assert data["name"].endswith(".mp3") and len(data["name"].encode("utf-8")) <= 200


# ----------------------------------------------------------------------------- jobs


def _media(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"fake media")
    return path


def test_jobs_end_to_end_upload_and_path(make_server, env) -> None:
    client, fake = make_server()
    tmp = env["tmp"]
    model = _gguf(tmp / "model.gguf")
    src = _media(tmp / "videos" / "meeting notes.mov")
    out = tmp / "Transcripts out"

    status, up = client.upload("song.mp3", b"audio bytes")
    assert status == 200
    upload_dir = client.srv.app.uploads.peek(up["upload_id"]).parent

    status, data = client.post("/api/jobs", {
        "items": [{"upload_id": up["upload_id"]}, {"path": str(src)}],
        "model_path": str(model),
        "output_dir": str(out),
        "formats": ["txt", "srt"],
    })
    assert status == 200, data
    assert len(data["job_ids"]) == 2

    jobs = client.wait_jobs()
    assert [j["state"] for j in jobs] == ["done", "done"], jobs
    assert [j["name"] for j in jobs] == ["song.mp3", "meeting notes.mov"]
    assert jobs[0]["source"] is None and jobs[1]["source"] == str(src.resolve())
    assert all(j["progress"] == 1.0 and j["output_dir"] == str(out) for j in jobs)

    resolved_out = out.resolve()
    assert jobs[0]["outputs"] == [str(resolved_out / "song.txt"), str(resolved_out / "song.srt")]
    assert jobs[1]["outputs"] == [str(resolved_out / "meeting notes.txt"), str(resolved_out / "meeting notes.srt")]
    assert (out / "song.txt").read_text(encoding="utf-8") == "hello from song.mp3\n"
    assert (out / "meeting notes.srt").is_file()
    assert not (src.parent / "meeting notes.txt").exists()  # nothing written next to the source

    assert fake.existed_during_job == [True, True]
    assert fake.calls[0][1].model_path == model and fake.calls[0][1].quiet is True
    assert not upload_dir.exists()  # temp upload removed after its job

    cfg = json.loads(env["cfg"].read_text(encoding="utf-8"))
    assert cfg["ui_output_dir"] == str(out) and cfg["ui_formats"] == ["txt", "srt"]

    # The upload was consumed: re-using its id is a plain 400.
    status, err = client.post("/api/jobs", {"items": [{"upload_id": up["upload_id"]}], "model_path": str(model),
                                            "output_dir": str(out)})
    assert status == 400 and "no longer available" in err["error"]


def test_jobs_folder_item_expands_media_only(make_server, env) -> None:
    client, fake = make_server()
    tmp = env["tmp"]
    model = _gguf(tmp / "model.gguf")
    folder = tmp / "batch"
    _media(folder / "a.wav")
    _media(folder / "b.mp4")
    (folder / "readme.txt").write_text("skip me")
    status, data = client.post("/api/jobs", {"items": [{"path": str(folder)}], "model_path": str(model),
                                             "output_dir": str(tmp / "out"), "formats": ["json"]})
    assert status == 200 and len(data["job_ids"]) == 2
    jobs = client.wait_jobs()
    assert sorted(j["name"] for j in jobs) == ["a.wav", "b.mp4"]
    assert (tmp / "out" / "a.json").is_file() and (tmp / "out" / "b.json").is_file()


def test_jobs_error_message_is_plain_and_hides_temp_path(make_server, env) -> None:
    fake = FakeTranscriber()
    fake.fail_with = "ffmpeg failed decoding {path}:\nInvalid data found when processing input"
    client, _ = make_server(transcriber=fake)
    model = _gguf(env["tmp"] / "model.gguf")
    _, up = client.upload("broken.webm", b"garbage")
    upload_dir = client.srv.app.uploads.peek(up["upload_id"]).parent
    status, _ = client.post("/api/jobs", {"items": [{"upload_id": up["upload_id"]}], "model_path": str(model),
                                          "output_dir": str(env["tmp"] / "out")})
    assert status == 200
    (job,) = client.wait_jobs()
    assert job["state"] == "error"
    assert "broken.webm" in job["message"] and "Invalid data" in job["message"]
    assert str(env["tmp"] / "uploads") not in job["message"]
    assert job["outputs"] == []
    assert not upload_dir.exists()


def test_jobs_validation_errors(make_server, env, monkeypatch) -> None:
    client, fake = make_server()
    tmp = env["tmp"]
    model = _gguf(tmp / "model.gguf")
    good = _media(tmp / "ok.mp3")
    base = {"model_path": str(model), "output_dir": str(tmp / "out"), "formats": ["txt"]}

    def post(**over):
        return client.post("/api/jobs", {**base, **over})

    status, data = client.post("/api/jobs", {"items": [{"path": str(good)}], "output_dir": str(tmp / "out")})
    assert status == 400 and "model" in data["error"].lower()
    status, data = post(model_path=str(tmp / "nope.gguf"), items=[{"path": str(good)}])
    assert status == 400 and "not found" in data["error"]
    assert post(formats=["vtt"], items=[{"path": str(good)}])[0] == 400
    assert post(items=[])[0] == 400
    status, data = post(items=[{"path": str(tmp / "missing.mp3")}])
    assert status == 400 and "not found" in data["error"]
    notes = tmp / "notes.txt"
    notes.write_text("x")
    status, data = post(items=[{"path": str(notes)}])
    assert status == 400 and "Not an audio or video file" in data["error"]
    assert post(items=[{"upload_id": "deadbeef"}])[0] == 400
    assert post(items=[{}])[0] == 400
    assert post(items=["just a string"])[0] == 400
    blocker = tmp / "a-file"
    blocker.write_text("x")
    status, data = post(output_dir=str(blocker), items=[{"path": str(good)}])
    assert status == 400 and "is a file" in data["error"]

    def missing() -> str:
        raise RuntimeError("nope")

    monkeypatch.setattr(ui_server, "find_ffmpeg", missing)
    status, data = post(items=[{"path": str(good)}])
    assert status == 400 and "ffmpeg" in data["error"] and "brew install ffmpeg" in data["error"]

    assert fake.calls == []
    assert client.get("/api/jobs")[1] == {"jobs": [], "busy": False}


def test_failed_submission_gives_uploads_back(make_server, env) -> None:
    client, _ = make_server()
    model = _gguf(env["tmp"] / "model.gguf")
    _, up = client.upload("keep.mp3", b"x")
    # Second item is invalid, so nothing is queued and the upload stays available.
    status, _ = client.post("/api/jobs", {"items": [{"upload_id": up["upload_id"]}, {"path": str(env["tmp"] / "no.mp3")}],
                                          "model_path": str(model), "output_dir": str(env["tmp"] / "out")})
    assert status == 400
    assert client.srv.app.uploads.peek(up["upload_id"]) is not None
    status, _ = client.post("/api/jobs", {"items": [{"upload_id": up["upload_id"]}], "model_path": str(model),
                                          "output_dir": str(env["tmp"] / "out")})
    assert status == 200
    assert client.wait_jobs()[0]["state"] == "done"


def test_cancel_queued_job_and_clear(make_server, env) -> None:
    fake = FakeTranscriber()
    fake.gate = threading.Event()
    client, _ = make_server(transcriber=fake)
    tmp = env["tmp"]
    model = _gguf(tmp / "model.gguf")
    first = _media(tmp / "first.mp3")
    _, up = client.upload("second.wav", b"y")
    upload_dir = client.srv.app.uploads.peek(up["upload_id"]).parent
    _, data = client.post("/api/jobs", {"items": [{"path": str(first)}, {"upload_id": up["upload_id"]}],
                                        "model_path": str(model), "output_dir": str(tmp / "out")})
    running_id, queued_id = data["job_ids"]
    for _ in range(300):
        if fake.calls:
            break
        threading.Event().wait(0.01)
    assert fake.calls, "worker never started"

    status, data = client.post(f"/api/jobs/{running_id}/cancel")
    assert status == 409 and "can't be stopped" in data["error"]
    status, data = client.post(f"/api/jobs/{queued_id}/cancel")
    assert status == 200 and data["job"]["state"] == "cancelled"
    assert not upload_dir.exists()
    assert client.post("/api/jobs/j999/cancel")[0] == 404

    _, listing = client.get("/api/jobs")
    assert listing["busy"] is True
    fake.gate.set()
    jobs = client.wait_jobs()
    assert {j["id"]: j["state"] for j in jobs} == {running_id: "done", queued_id: "cancelled"}
    assert len(fake.calls) == 1

    status, data = client.post("/api/jobs/clear")
    assert status == 200 and data == {"ok": True}
    assert client.get("/api/jobs")[1] == {"jobs": [], "busy": False}


# ----------------------------------------------------------------------------- open folder


def test_open_allowed_and_forbidden_paths(make_server, env) -> None:
    client, _ = make_server()
    tmp = env["tmp"]
    model = _gguf(tmp / "model.gguf")
    out = tmp / "out"
    client.post("/api/jobs", {"items": [{"path": str(_media(tmp / "talk.mp3"))}], "model_path": str(model),
                              "output_dir": str(out)})
    (job,) = client.wait_jobs()

    assert client.post("/api/open", {"path": str(out)}) == (200, {"ok": True})
    assert client.post("/api/open", {"path": job["outputs"][0]})[0] == 200
    assert env["opened"] == [out.resolve(), Path(job["outputs"][0])]

    status, data = client.post("/api/open", {"path": str(tmp)})
    assert status == 403
    assert client.post("/api/open", {"path": "/etc"})[0] == 403
    assert client.post("/api/open", {"path": str(out / ".." / "..")})[0] == 403
    assert client.post("/api/open", {"path": "relative"})[0] == 400
    assert len(env["opened"]) == 2


def test_open_settings_output_dir(client: Client, env) -> None:
    out = env["tmp"] / "chosen"
    client.post("/api/settings", {"output_dir": str(out)})
    status, data = client.post("/api/open", {"path": str(out)})
    assert status == 404 and "does not exist" in data["error"]
    assert not out.exists()  # nothing created
    out.mkdir()
    assert client.post("/api/open", {"path": str(out)})[0] == 200
    assert env["opened"] == [out.resolve()]


# ----------------------------------------------------------------------------- native dialogs


def test_dialogs_unavailable_return_501(client: Client) -> None:
    for kind in ("files", "folder", "model"):
        status, data = client.post(f"/api/dialog/{kind}")
        assert status == 501, kind
        assert "drag and drop" in data["error"]
    assert client.post("/api/dialog/other")[0] == 404


def test_dialog_endpoints_with_fake_picker(client: Client, env, monkeypatch) -> None:
    monkeypatch.setattr(dialogs, "dialog_tool", lambda *a, **k: "zenity")
    model = _gguf(env["tmp"] / "m.gguf")
    not_model = env["tmp"] / "x.gguf"
    not_model.write_bytes(b"nope")
    replies: list[list[str]] = []
    commands: list[list[str]] = []

    def fake_run(cmd):
        commands.append(list(cmd))
        return replies.pop(0)

    monkeypatch.setattr(dialogs, "run_dialog", fake_run)

    assert client.get("/api/status")[1]["native_dialogs"] is True

    replies.append(["/media/a.mp3", "/media/b c.mp4"])
    assert client.post("/api/dialog/files") == (200, {"paths": ["/media/a.mp3", "/media/b c.mp4"]})
    assert commands[-1][0] == "zenity" and "--multiple" in commands[-1]
    replies.append([])
    assert client.post("/api/dialog/files") == (200, {"paths": []})

    replies.append([str(env["tmp"])])
    assert client.post("/api/dialog/folder", {"initial": str(env["tmp"])}) == (200, {"path": str(env["tmp"])})
    assert f"--filename={env['tmp']}/" in commands[-1]
    replies.append([])
    assert client.post("/api/dialog/folder", {"initial": "/definitely/not/here"}) == (200, {"path": None})
    assert not any(a.startswith("--filename") for a in commands[-1])

    replies.append([str(model)])
    assert client.post("/api/dialog/model") == (200, {"path": str(model)})
    replies.append([])
    assert client.post("/api/dialog/model") == (200, {"path": None})
    replies.append([str(not_model)])
    status, data = client.post("/api/dialog/model")
    assert status == 400 and "not a GGUF" in data["error"]


def test_dialog_failure_is_reported(client: Client, monkeypatch) -> None:
    monkeypatch.setattr(dialogs, "dialog_tool", lambda *a, **k: "osascript")

    def broken(cmd):
        raise dialogs.DialogError("The file dialog failed: boom")

    monkeypatch.setattr(dialogs, "run_dialog", broken)
    status, data = client.post("/api/dialog/files")
    assert status == 500 and "boom" in data["error"]


# ----------------------------------------------------------------------------- entry point


def test_main_prints_url_and_respects_no_browser(monkeypatch, env, capsys) -> None:
    created: list[ui_server.UIServer] = []
    real_create = ui_server.create_server

    def create(port=0, **kw):
        srv = real_create(port, config_path=env["cfg"], upload_root=env["tmp"] / "uploads", **kw)
        created.append(srv)
        return srv

    def fake_serve(self, poll_interval=0.5):
        raise KeyboardInterrupt

    opened: list[str] = []
    monkeypatch.setattr(ui_server, "create_server", create)
    monkeypatch.setattr(ui_server.UIServer, "serve_forever", fake_serve)
    monkeypatch.setattr(ui_server.webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.delenv("PARAKEET_UI_NO_BROWSER", raising=False)

    assert ui_server.main(["--no-browser"]) == 0
    assert opened == []
    out = capsys.readouterr().out
    assert f"http://127.0.0.1:{created[0].port}/?t={created[0].token}" in out

    assert ui_server.main([]) == 0
    assert opened == [created[1].url]

    monkeypatch.setenv("PARAKEET_UI_NO_BROWSER", "1")
    assert ui_server.main([]) == 0
    assert opened == [created[1].url]


# ----------------------------------------------------------------------------- catalog, downloads, load, log, assets


def test_catalog_check_load_and_log_endpoints(make_server, env) -> None:
    class FakeBackendEngine:
        backend_name = "MTL0"

        def close(self) -> None:
            pass

    models_dir = env["tmp"] / "models"
    models_dir.mkdir()
    local = _gguf(models_dir / "parakeet-unified-en-0.6b-Q8_0.gguf", name="Parakeet")
    client, _ = make_server(
        models_dir=models_dir,
        engine_factory=lambda _p: FakeBackendEngine(),
    )

    status, cat_data = client.get("/api/catalog")
    assert status == 200
    assert cat_data["models_dir"] == str(models_dir)
    by_id = {m["id"]: m for m in cat_data["models"]}
    assert by_id["parakeet-unified-en-0.6b-q8_0"]["local_path"] == str(local)
    assert by_id["parakeet-tdt-0.6b-v3-q8_0"]["local_path"] is None

    q_local = urllib.parse.quote(str(local), safe="")
    status, check = client.get(f"/api/models/check?path={q_local}")
    assert status == 200
    assert check["exists"] is True and check["is_gguf"] is True and check["is_asr"] is True
    assert check["loaded"] is False

    status, loaded = client.post("/api/models/load", {"path": str(local)})
    assert status == 200 and loaded["engine"]["state"] in ("loading", "loaded")
    assert client.srv.app.jobs.wait_idle(5)

    _, st = client.get("/api/status")
    assert st["engine"]["state"] == "loaded"
    assert st["engine"]["backend"] == "MTL0"
    assert st["host"] == "127.0.0.1" and st["port"] == client.srv.port

    _, check_after = client.get(f"/api/models/check?path={q_local}")
    assert check_after["loaded"] is True

    status, log_data = client.get("/api/log?after=0")
    assert status == 200
    assert any("Loaded" in line["text"] for line in log_data["lines"])
    assert client.get(f"/api/log?after={log_data['next']}")[1]["lines"] == []
    assert client.get("/api/log?after=nope")[0] == 400


def test_download_endpoints_mock_server_and_discard(make_server, env) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    models_dir = env["tmp"] / "dl_models"
    models_dir.mkdir()
    target_id = "sensevoice-small-q8_0"
    target_file = "SenseVoiceSmall-Q8_0.gguf"
    buf_path = env["tmp"] / "src_tiny.gguf"
    _gguf(buf_path, arch="sensevoice", name="SenseVoice Tiny")
    payload = buf_path.read_bytes()

    class MockHF(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            if self.path == f"/{target_file}":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_response(404)
                self.end_headers()

    mock = ThreadingHTTPServer(("127.0.0.1", 0), MockHF)
    mock_thread = threading.Thread(target=mock.serve_forever, daemon=True)
    mock_thread.start()

    try:
        class FakeBackendEngine:
            backend_name = "CPU"

        client, _ = make_server(
            models_dir=models_dir,
            catalog_base_url=f"http://127.0.0.1:{mock.server_address[1]}",
            engine_factory=lambda _p: FakeBackendEngine(),
        )
        # Seed a partial file for another model and verify discard removes it.
        other_part = models_dir / "parakeet-tdt-0.6b-v3-Q8_0.gguf.part"
        other_part.write_bytes(b"partial")
        assert client.post("/api/downloads/discard", {"model_id": "parakeet-tdt-0.6b-v3-q8_0"})[0] == 200
        assert not other_part.exists()

        assert client.post("/api/downloads", {"id": "does-not-exist"})[0] == 404
        assert client.post("/api/downloads/d999/cancel")[0] == 404

        status, started = client.post("/api/downloads", {"id": target_id, "load": True})
        assert status == 200
        assert client.srv.app.downloads.wait_all(5)
        assert client.srv.app.jobs.wait_idle(5)

        dls = client.get("/api/downloads")[1]["downloads"]
        assert dls and dls[0]["id"] == started["download"]["id"]
        assert dls[0]["state"] == "done" and dls[0]["progress"] == 1.0
        assert (models_dir / target_file).read_bytes() == payload

        _, st = client.get("/api/status")
        assert st["engine"]["state"] == "loaded"
        assert st["settings"]["model_path"] == str((models_dir / target_file).resolve())
    finally:
        mock.shutdown()
        mock.server_close()
        mock_thread.join(5)


def test_resolve_static_target_allows_assets_and_blocks_traversal(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    assets = static_dir / "assets"
    assets.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html></html>")
    (assets / "main.js").write_text("export {}")
    (assets / "font.woff2").write_bytes(b"wOF2")

    assert ui_server._resolve_static_target("/", static_dir)[1].startswith("text/html")
    assert ui_server._resolve_static_target("/assets/main.js", static_dir)[1].startswith("text/javascript")
    assert ui_server._resolve_static_target("/assets/font.woff2", static_dir)[1] == "font/woff2"
    for bad in ("/assets/../server.py", "/assets/.hidden", "/assets/sub/a.js", "/..%2fetc/passwd", "/a\\b.js"):
        assert ui_server._resolve_static_target(bad, static_dir) is None, bad
