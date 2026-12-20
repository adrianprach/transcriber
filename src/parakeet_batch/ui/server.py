"""Local web UI server: stdlib HTTP on 127.0.0.1, JSON API + static front end.

Security: bound to 127.0.0.1 only; every request must carry a matching Host header
(DNS-rebinding guard) and every /api/* request the per-run random token in the
``X-Parakeet-Token`` header (a custom header also forces a CORS preflight we never answer).
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import sys
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
from urllib.parse import parse_qs, urlsplit

from .. import __version__, catalog, cli, engine as engine_mod
from ..audio import find_ffmpeg
from ..config import get_saved_model, load_config, save_config, save_model_choice
from ..models import GgufModelInfo, _format_size, discover_gguf_models, read_gguf_info
from . import dialogs
from .downloads import DownloadManager, DownloadManagerError
from .jobs import JobError, JobManager, JobSpec, LogBuffer, UploadStore

HOST = "127.0.0.1"
TOKEN_HEADER = "X-Parakeet-Token"
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_ROOT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}
STATIC_ASSET_TYPES = {
    **STATIC_ROOT_TYPES,
    ".woff2": "font/woff2",
    ".woff": "font/woff",
}
DEFAULT_FORMATS = ["txt", "srt"]
MAX_JSON_BODY = 1024 * 1024
UPLOAD_CHUNK = 1024 * 1024

DiscoverFn = Callable[[], Sequence[GgufModelInfo]]


class ApiError(Exception):
    """An error returned to the browser as ``{"error": message}`` with an HTTP status."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# ----------------------------------------------------------------------------- helpers


def default_output_dir() -> Path:
    return Path.home() / "Transcripts"


def ffmpeg_install_hint(platform: str = sys.platform) -> str:
    if platform == "darwin":
        return "brew install ffmpeg"
    if platform == "win32":
        return "winget install ffmpeg"
    return "sudo apt install ffmpeg (Debian/Ubuntu) or sudo dnf install ffmpeg (Fedora)"


def ffmpeg_status() -> dict[str, Any]:
    """{"ok": True, "path": ...} or {"ok": False, "message": ..., "install": ...}."""
    try:
        path = find_ffmpeg()
    except RuntimeError:
        path = None
    if path and (Path(path).is_file() or shutil.which(path)):
        return {"ok": True, "path": path}
    return {
        "ok": False,
        "message": "ffmpeg was not found. It is needed to read audio and video files.",
        "install": ffmpeg_install_hint(),
    }


def native_status() -> dict[str, Any]:
    try:
        lib_path = engine_mod.find_library()
        return {"ok": True, "path": str(lib_path), "message": None}
    except FileNotFoundError as exc:
        return {"ok": False, "path": None, "message": str(exc).splitlines()[0]}


def _resolve_static_target(url_path: str, static_dir: Path = STATIC_DIR) -> Optional[tuple[Path, str]]:
    if "\\" in url_path or "\x00" in url_path or "%" in url_path:
        return None
    if url_path in ("/", "/index.html"):
        return static_dir / "index.html", "text/html; charset=utf-8"
    if not url_path.startswith("/"):
        return None
    rel = url_path[1:]
    parts = rel.split("/")
    if any(not p or p.startswith(".") or p in (".", "..") for p in parts):
        return None
    if len(parts) == 1:
        ctype = STATIC_ROOT_TYPES.get(Path(parts[0]).suffix.lower())
    elif len(parts) == 2 and parts[0] == "assets":
        ctype = STATIC_ASSET_TYPES.get(Path(parts[1]).suffix.lower())
    else:
        return None
    if ctype is None:
        return None
    base = static_dir.resolve()
    target = (base.joinpath(*parts)).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target, ctype


def sanitize_filename(raw: str) -> str:
    """Basename of an uploaded file with path separators, NULs and control characters removed."""
    name = raw.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().lstrip(".")
    if not name:
        return ""
    stem, ext = os.path.splitext(name)
    # Most filesystems cap a name at 255 *bytes*; keep well under it, measured in UTF-8.
    while len(name) > 200 or len(name.encode("utf-8")) > 200:
        if not stem:
            return ""
        stem = stem[:-1]
        name = stem + ext
    return name


def _is_gguf(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"GGUF"
    except OSError:
        return False


def _resolve(path: Path) -> Path:
    try:
        return path.expanduser().resolve()
    except OSError:
        return path.expanduser().absolute()


def _parse_formats(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError(400, "Formats must be a list such as [\"txt\", \"srt\"].")
    try:
        return cli.parse_formats(",".join(value))
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc


def _abs_path(value: Any, what: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, f"Please choose {what}.")
    path = Path(value.strip()).expanduser()
    if not path.is_absolute():
        raise ApiError(400, f"{what[0].upper()}{what[1:]} must be a full path: {value}")
    return path


# ----------------------------------------------------------------------------- app state


class UIApp:
    """Everything the request handlers need: settings, model cache, jobs and uploads."""

    def __init__(
        self,
        *,
        job_manager: Optional[JobManager] = None,
        uploads: Optional[UploadStore] = None,
        discover_models: Optional[DiscoverFn] = None,
        config_path: Optional[Path] = None,
        models_dir: Optional[Path] = None,
        catalog_base_url: Optional[str] = None,
        platform: str = sys.platform,
    ) -> None:
        self.logs = LogBuffer()
        if job_manager is None:
            self.jobs = JobManager(on_log=self.logs.append)
        else:
            self.jobs = job_manager
            self.jobs.set_log_callback(self.logs.append)
        self.uploads = uploads or UploadStore()
        self.discover = discover_models or discover_gguf_models
        self.config_path = config_path
        self.models_dir = (models_dir if models_dir is not None else catalog.default_models_dir()).expanduser()
        self.platform = platform
        self._models_lock = threading.Lock()  # serialises discovery; never held with job locks
        self._models: Optional[list[GgufModelInfo]] = None
        self._extra_models: dict[Path, GgufModelInfo] = {}
        self._dialog_lock = threading.Lock()
        self.downloads = DownloadManager(
            models_dir=self.models_dir,
            base_url=catalog_base_url,
            on_log=self.logs.append,
            on_done=self._on_download_done,
        )
        self.logs.append("info", f"parakeet-batch {__version__} UI ready")

    # --- settings

    def settings(self) -> dict[str, Any]:
        cfg = load_config(self.config_path)
        saved = get_saved_model(self.config_path)
        out_dir = cfg.get("ui_output_dir")
        formats = cfg.get("ui_formats")
        try:
            formats = cli.parse_formats(",".join(formats)) if isinstance(formats, list) else None
        except (ValueError, TypeError):
            formats = None
        return {
            "model_path": str(saved) if saved else None,
            "output_dir": out_dir if isinstance(out_dir, str) and out_dir.strip() else str(default_output_dir()),
            "formats": formats or list(DEFAULT_FORMATS),
        }

    def save_settings(self, output_dir: Optional[Path] = None, formats: Optional[list[str]] = None) -> None:
        cfg = load_config(self.config_path)
        if output_dir is not None:
            cfg["ui_output_dir"] = str(output_dir)
        if formats is not None:
            cfg["ui_formats"] = list(formats)
        save_config(cfg, self.config_path)

    # --- models

    def model_dict(self, info: GgufModelInfo, default: Optional[Path]) -> dict[str, Any]:
        return {
            "path": str(info.path),
            "file": info.path.name,
            "name": info.name,
            "architecture": info.architecture,
            "size": _format_size(info.size_bytes),
            "size_bytes": info.size_bytes,
            "is_asr": info.is_asr,
            "is_default": default is not None and _resolve(info.path) == default,
            "exists": info.path.is_file(),
            "catalog_id": catalog.match_catalog_id(info.path),
        }

    def _known_local_by_filename(self) -> dict[str, Path]:
        with self._models_lock:
            if self._models is None:
                self._models = [m for m in self.discover() if m.is_asr]
            models = list(self._models)
            extras = list(self._extra_models.values())
        saved = get_saved_model(self.config_path)
        by_name: dict[str, Path] = {}
        if saved is not None and saved.is_file():
            by_name[saved.name.lower()] = saved
        for info in models + extras:
            if info.path.is_file():
                by_name.setdefault(info.path.name.lower(), info.path)
        return by_name

    def list_catalog(self) -> dict[str, Any]:
        by_name = self._known_local_by_filename()
        entries = []
        for entry in catalog.CATALOG:
            in_dir = self.models_dir / entry.filename
            local = in_dir if in_dir.is_file() else by_name.get(entry.filename.lower())
            part = catalog.partial_size(self.models_dir, entry) if local is None else 0
            entries.append(entry.to_dict(local_path=local, partial_bytes=part))
        return {"models_dir": str(self.models_dir), "models": entries}

    def check_model(self, raw_path: Any) -> dict[str, Any]:
        path = _abs_path(raw_path, "a model file")
        exists = path.is_file()
        is_gguf = _is_gguf(path) if exists else False
        info = read_gguf_info(path) if (exists and is_gguf) else None
        return {
            "path": str(path),
            "exists": exists,
            "is_gguf": is_gguf,
            "is_asr": bool(info.is_asr) if info is not None else False,
            "size": _format_size(info.size_bytes) if info is not None else None,
            "loaded": self.jobs.is_model_loaded(path) if exists else False,
        }

    def load_model(self, raw_path: Any) -> dict[str, Any]:
        selected = self.select_model(raw_path, save_default=True)
        path = _abs_path(raw_path, "a model file")
        try:
            eng_status = self.jobs.preload_model(path)
        except JobError as exc:
            raise ApiError(exc.status, str(exc)) from exc
        return {
            "engine": eng_status,
            "model": selected["model"],
            "warning": selected["warning"],
        }

    def start_download(self, model_id: Any, *, load: bool = True) -> dict[str, Any]:
        if not isinstance(model_id, str) or not model_id.strip():
            raise ApiError(400, "Please choose a catalog model to download.")
        entry = catalog.get_catalog_model(model_id.strip())
        if entry is None:
            raise ApiError(404, f"Unknown model id: {model_id}")
        by_name = self._known_local_by_filename()
        in_dir = self.models_dir / entry.filename
        existing = in_dir if in_dir.is_file() else by_name.get(entry.filename.lower())
        try:
            return self.downloads.start(entry.id, load=load, existing_local=existing)
        except DownloadManagerError as exc:
            raise ApiError(exc.status, exc.message) from exc

    def cancel_download(self, download_id: str) -> dict[str, Any]:
        try:
            return self.downloads.cancel(download_id)
        except DownloadManagerError as exc:
            raise ApiError(exc.status, exc.message) from exc

    def discard_download(self, model_id: Any) -> None:
        if not isinstance(model_id, str) or not model_id.strip():
            raise ApiError(400, "Missing model_id.")
        try:
            self.downloads.discard_partial(model_id.strip())
        except DownloadManagerError as exc:
            raise ApiError(exc.status, exc.message) from exc

    def _on_download_done(self, _entry: catalog.CatalogModel, path: Path, should_load: bool) -> None:
        with self._models_lock:
            self._models = None
        self.select_model(str(path), save_default=True)
        if should_load:
            self.jobs.preload_model(path)

    def list_models(self, refresh: bool = False) -> dict[str, Any]:
        with self._models_lock:
            if self._models is None or refresh:
                self._models = [m for m in self.discover() if m.is_asr]
            models = list(self._models)
            extras = list(self._extra_models.values())
        saved = get_saved_model(self.config_path)
        default = _resolve(saved) if saved else None

        seen: set[Path] = set()
        ordered: list[GgufModelInfo] = []
        if saved is not None:
            ordered.append(read_gguf_info(saved))
            seen.add(default)  # type: ignore[arg-type]
        for info in models + extras:
            key = _resolve(info.path)
            if key not in seen:
                seen.add(key)
                ordered.append(info)
        return {
            "models": [self.model_dict(m, default) for m in ordered],
            "default": str(saved) if saved else None,
        }

    def select_model(self, raw_path: Any, save_default: bool) -> dict[str, Any]:
        path = _abs_path(raw_path, "a model file")
        if not path.is_file():
            raise ApiError(404, f"Model file not found: {path}")
        if not _is_gguf(path):
            raise ApiError(400, f"{path.name} is not a GGUF model file.")
        info = read_gguf_info(path)
        warning = None
        if not info.is_asr:
            warning = f"{path.name} does not look like a speech-recognition model; transcription may fail."
        with self._models_lock:
            self._extra_models[_resolve(path)] = info
        if save_default:
            save_model_choice(path, self.config_path)
        saved = get_saved_model(self.config_path)
        return {"model": self.model_dict(info, _resolve(saved) if saved else None), "warning": warning}

    # --- jobs

    def create_jobs(self, body: dict[str, Any]) -> list[str]:
        settings = self.settings()
        model_raw = body.get("model_path") or settings["model_path"]
        if not model_raw:
            raise ApiError(400, "Please choose a model first.")
        model = _abs_path(model_raw, "a model file")
        if not model.is_file():
            raise ApiError(400, f"Model file not found: {model}")
        formats = _parse_formats(body.get("formats", settings["formats"]))
        output_dir = _abs_path(body.get("output_dir") or settings["output_dir"], "an output folder")
        if output_dir.exists() and not output_dir.is_dir():
            raise ApiError(400, f"The output folder is a file, not a folder: {output_dir}")

        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ApiError(400, "Add at least one audio or video file.")
        if not ffmpeg_status()["ok"]:
            raise ApiError(400, f"ffmpeg is not installed. Install it with: {ffmpeg_install_hint()}")

        planned: list[tuple[Path, Optional[str], Optional[str], Optional[str]]] = []  # path, name, source, upload_id
        for item in items:
            if not isinstance(item, dict):
                raise ApiError(400, "Each item must be {\"upload_id\": ...} or {\"path\": ...}.")
            if item.get("upload_id"):
                upload_id = str(item["upload_id"])
                up = self.uploads.peek(upload_id)
                if up is None:
                    raise ApiError(400, "An uploaded file is no longer available; please add it again.")
                planned.append((up, up.name, None, upload_id))
            elif item.get("path"):
                src = _abs_path(item["path"], "a file")
                if not src.exists():
                    raise ApiError(400, f"File not found: {src}")
                try:
                    found = cli.collect_inputs([src])
                except FileNotFoundError as exc:
                    raise ApiError(400, str(exc)) from exc
                for p in found:
                    if p.suffix.lower() not in cli.MEDIA_EXTS:
                        raise ApiError(400, f"Not an audio or video file: {p.name}")
                    planned.append((p, p.name, str(p), None))
            else:
                raise ApiError(400, "Each item must have an upload_id or a path.")

        claimed: dict[str, Path] = {}
        specs: list[JobSpec] = []
        try:
            for path, name, source, upload_id in planned:
                cleanup = None
                if upload_id is not None:
                    got = self.uploads.claim(upload_id)
                    if got is None:
                        raise ApiError(400, "An uploaded file was already queued; please add it again.")
                    claimed[upload_id] = got
                    cleanup = got.parent
                specs.append(JobSpec(path, model, output_dir, formats, name=name, source=source, cleanup_dir=cleanup))
            ids = self.jobs.submit(specs)
        except (ApiError, JobError) as exc:
            for upload_id, got in claimed.items():  # give uploads back so the user can retry
                self.uploads.commit(upload_id, got)
            if isinstance(exc, JobError):
                raise ApiError(exc.status, str(exc)) from exc
            raise
        try:
            self.save_settings(output_dir=output_dir, formats=formats)
        except OSError:
            pass  # remembering settings is best-effort
        return ids

    # --- open folder

    def open_path(self, raw: Any) -> None:
        path = _abs_path(raw, "a folder")
        target = _resolve(path)
        allowed = {_resolve(p) for p in self.jobs.known_paths()}
        allowed.add(_resolve(Path(self.settings()["output_dir"])))
        if target not in allowed:
            raise ApiError(403, "That folder can't be opened from here.")
        if not target.exists():
            raise ApiError(404, f"The folder does not exist yet: {target}")
        try:
            dialogs.open_in_file_manager(target, self.platform)
        except dialogs.DialogError as exc:
            raise ApiError(500, str(exc)) from exc

    # --- native dialogs

    def run_dialog(self, cmd: Optional[list[str]]) -> list[str]:
        if cmd is None:
            raise ApiError(501, "No native file dialog is available here; use drag and drop or the upload button.")
        if not self._dialog_lock.acquire(blocking=False):
            raise ApiError(409, "A file dialog is already open.")
        try:
            return dialogs.run_dialog(cmd)
        except dialogs.DialogError as exc:
            raise ApiError(500, str(exc)) from exc
        finally:
            self._dialog_lock.release()

    def close(self) -> None:
        self.downloads.shutdown()
        self.jobs.shutdown()
        self.uploads.cleanup_all()


# ----------------------------------------------------------------------------- HTTP layer


class UIServer(ThreadingHTTPServer):
    """HTTP server with the app state, the access token and the bound port."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, app: UIApp, token: Optional[str] = None) -> None:
        self.app = app
        self.token = token or secrets.token_urlsafe(24)
        super().__init__((HOST, port), UIRequestHandler)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"{HOST}:{self.port}", f"localhost:{self.port}"}
        self._closed = False

    @property
    def base_url(self) -> str:
        return f"http://{HOST}:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.base_url}/?t={self.token}"

    def serve_in_background(self) -> threading.Thread:
        """Start serve_forever() on a daemon thread (handy for tests)."""
        thread = threading.Thread(target=self.serve_forever, name="parakeet-ui-http", daemon=True)
        thread.start()
        return thread

    def close(self) -> None:
        """Stop serving (if running), free the socket and clean up jobs and temp uploads."""
        if self._closed:
            return
        self._closed = True
        if getattr(self, "_serving", False):
            self.shutdown()
        self.server_close()
        self.app.close()

    def serve_forever(self, poll_interval: float = 0.5) -> None:
        self._serving = True
        try:
            super().serve_forever(poll_interval)
        finally:
            self._serving = False


class UIRequestHandler(BaseHTTPRequestHandler):
    server: UIServer
    server_version = "parakeet-batch-ui"
    sys_version = ""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - quiet by default
        pass

    # --- response helpers

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, status: int, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._common_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _send_error(self, status: int, message: str) -> None:
        self.close_connection = True
        self._send_json(status, {"error": message})

    def _read_json(self) -> dict[str, Any]:
        length = self._content_length()
        if length > MAX_JSON_BODY:
            raise ApiError(413, "Request too large.")
        raw = self.rfile.read(length) if length else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(400, "Request body is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        return data

    def _content_length(self) -> int:
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        try:
            length = int(raw)
        except ValueError as exc:
            raise ApiError(400, "Invalid Content-Length.") from exc
        if length < 0:
            raise ApiError(400, "Invalid Content-Length.")
        return length

    # --- security

    def _host_ok(self) -> bool:
        return (self.headers.get("Host") or "").strip().lower() in self.server.allowed_hosts

    def _token_ok(self) -> bool:
        given = self.headers.get(TOKEN_HEADER) or ""
        return hmac.compare_digest(given.encode("utf-8"), self.server.token.encode("utf-8"))

    # --- dispatch

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._send_error(405, "Method not allowed.")

    do_DELETE = do_PATCH = do_OPTIONS = do_PUT

    def _dispatch(self, method: str) -> None:
        if not self._host_ok():
            self._send_error(403, "Forbidden host.")
            return
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        if not path.startswith("/api/"):
            if method == "GET":
                self._serve_static(path)
            else:
                self._send_error(405, "Method not allowed.")
            return
        if not self._token_ok():
            self._send_error(403, "Missing or wrong access token. Reopen the link printed in the terminal.")
            return
        try:
            status, payload = self._route(method, path, query)
            self._send_json(status, payload)
        except ApiError as exc:
            self._send_error(exc.status, exc.message)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # unexpected: report plainly rather than dropping the connection
            self._send_error(500, f"Unexpected error: {exc}")

    def _serve_static(self, path: str) -> None:
        resolved = _resolve_static_target(path)
        if resolved is None:
            self._send_error(404, "Not found.")
            return
        target, ctype = resolved
        if not target.is_file():
            self._send_error(404, "Not found.")
            return
        try:
            data = target.read_bytes()
        except OSError:
            self._send_error(500, f"UI file {target.name} could not be read.")
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._common_headers()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _route(self, method: str, path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
        app = self.server.app
        if method == "GET":
            if path == "/api/status":
                return 200, self._status()
            if path == "/api/models":
                refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
                return 200, app.list_models(refresh=refresh)
            if path == "/api/models/check":
                return 200, app.check_model(query.get("path", [""])[0])
            if path == "/api/catalog":
                return 200, app.list_catalog()
            if path == "/api/downloads":
                return 200, {"downloads": app.downloads.list_downloads()}
            if path == "/api/jobs":
                return 200, {"jobs": app.jobs.list_jobs(), "busy": app.jobs.busy}
            if path == "/api/log":
                try:
                    after = max(0, int(query.get("after", ["0"])[0]))
                except ValueError as exc:
                    raise ApiError(400, "Invalid after parameter.") from exc
                return 200, app.logs.since(after)

        if method == "POST":
            if path == "/api/upload":
                return 200, self._upload(query)
            body = self._read_json()
            if path == "/api/models/select":
                return 200, app.select_model(body.get("path"), bool(body.get("save_default")))
            if path == "/api/models/load":
                return 200, app.load_model(body.get("path"))
            if path == "/api/downloads":
                return 200, {"download": app.start_download(body.get("id"), load=bool(body.get("load", True)))}
            if path == "/api/downloads/discard":
                app.discard_download(body.get("model_id"))
                return 200, {"ok": True}
            m_dl = re.fullmatch(r"/api/downloads/([A-Za-z0-9_-]+)/cancel", path)
            if m_dl:
                return 200, {"download": app.cancel_download(m_dl.group(1)), "ok": True}
            if path == "/api/settings":
                return 200, self._settings(body)
            if path == "/api/jobs":
                return 200, {"job_ids": app.create_jobs(body)}
            if path == "/api/jobs/clear":
                app.jobs.clear_finished()
                return 200, {"ok": True}
            m = re.fullmatch(r"/api/jobs/([A-Za-z0-9_-]+)/cancel", path)
            if m:
                try:
                    return 200, {"job": app.jobs.cancel(m.group(1))}
                except JobError as exc:
                    raise ApiError(exc.status, str(exc)) from exc
            if path == "/api/open":
                app.open_path(body.get("path"))
                return 200, {"ok": True}
            if path.startswith("/api/dialog/"):
                return 200, self._dialog(path[len("/api/dialog/"):], body)
        raise ApiError(404, "Not found.")

    # --- endpoint bodies

    def _status(self) -> dict[str, Any]:
        app = self.server.app
        return {
            "version": __version__,
            "platform": app.platform,
            "ffmpeg": ffmpeg_status(),
            "native": native_status(),
            "engine": app.jobs.engine_status(),
            "models_dir": str(app.models_dir),
            "host": HOST,
            "port": self.server.port,
            "native_dialogs": dialogs.dialogs_available(app.platform),
            "media_exts": sorted(cli.MEDIA_EXTS),
            "settings": app.settings(),
            "default_output_dir": str(default_output_dir()),
        }

    def _settings(self, body: dict[str, Any]) -> dict[str, Any]:
        app = self.server.app
        output_dir = None
        formats = None
        if "output_dir" in body:
            output_dir = _abs_path(body["output_dir"], "an output folder")
        if "formats" in body:
            formats = _parse_formats(body["formats"])
        app.save_settings(output_dir=output_dir, formats=formats)
        return {"settings": app.settings()}

    def _dialog(self, kind: str, body: dict[str, Any]) -> dict[str, Any]:
        app = self.server.app
        if kind == "files":
            cmd = dialogs.build_files_command(app.platform, media_exts=sorted(cli.MEDIA_EXTS))
            return {"paths": app.run_dialog(cmd)}
        if kind == "folder":
            initial = body.get("initial")
            start = Path(initial).expanduser() if isinstance(initial, str) and initial.strip() else None
            start_str = str(start) if start is not None and start.is_dir() else None
            picked = app.run_dialog(dialogs.build_folder_command(app.platform, initial=start_str))
            return {"path": picked[0] if picked else None}
        if kind == "model":
            picked = app.run_dialog(dialogs.build_model_command(app.platform))
            if not picked:
                return {"path": None}
            chosen = Path(picked[0])
            if not _is_gguf(chosen):
                raise ApiError(400, f"{chosen.name} is not a GGUF model file (.gguf).")
            return {"path": str(chosen)}
        raise ApiError(404, "Not found.")

    def _upload(self, query: dict[str, list[str]]) -> dict[str, Any]:
        uploads = self.server.app.uploads
        name = sanitize_filename(query.get("name", [""])[0])
        if not name:
            raise ApiError(400, "Missing file name.")
        if Path(name).suffix.lower() not in cli.MEDIA_EXTS:
            raise ApiError(400, f"{name} is not a supported audio or video file.")
        if self.headers.get("Content-Length") is None:
            raise ApiError(411, "Content-Length is required for uploads.")
        remaining = self._content_length()

        upload_id, dest = uploads.new_path(name)
        written = 0
        try:
            with dest.open("wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(UPLOAD_CHUNK, remaining))
                    if not chunk:
                        raise ApiError(400, "Upload was interrupted.")
                    fh.write(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
        except BaseException:
            uploads.discard(upload_id)
            raise
        uploads.commit(upload_id, dest)
        return {"upload_id": upload_id, "name": name, "size_bytes": written}


# ----------------------------------------------------------------------------- entry points


def create_server(
    port: int = 0,
    *,
    job_manager: Optional[JobManager] = None,
    discover_models: Optional[DiscoverFn] = None,
    config_path: Optional[Path] = None,
    models_dir: Optional[Path] = None,
    catalog_base_url: Optional[str] = None,
    upload_root: Optional[Path] = None,
    token: Optional[str] = None,
    platform: str = sys.platform,
) -> UIServer:
    """Build (but don't start) the UI server bound to 127.0.0.1:``port`` (0 = any free port)."""
    app = UIApp(
        job_manager=job_manager,
        uploads=UploadStore(upload_root),
        discover_models=discover_models,
        config_path=config_path,
        models_dir=models_dir,
        catalog_base_url=catalog_base_url,
        platform=platform,
    )
    try:
        return UIServer(port, app, token=token)
    except BaseException:
        app.close()
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parakeet-batch ui",
        description="Open the parakeet-batch drag-and-drop transcription window in your browser.",
    )
    parser.add_argument("--port", type=int, default=0, help="Port on 127.0.0.1 (default: a free port)")
    parser.add_argument("--no-browser", action="store_true", help="Don't open the browser automatically")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        server = create_server(args.port)
    except OSError as exc:
        print(f"Error: could not start the UI server on port {args.port}: {exc}", file=sys.stderr)
        return 1

    # Ctrl+C / SIGTERM stop the server once; repeats are ignored so they can't interrupt cleanup
    # (e.g. while the model is being freed). Original handlers are restored on return.
    stop_signals = (signal.SIGINT, signal.SIGTERM)
    previous: dict = {}

    def _on_stop(_signum: int, _frame: Any) -> None:
        for sig in stop_signals:
            signal.signal(sig, signal.SIG_IGN)
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        for sig in stop_signals:
            try:
                previous[sig] = signal.signal(sig, _on_stop)
            except (ValueError, OSError):
                pass

    print(f"parakeet-batch UI running at {server.url} (Ctrl+C to stop)", flush=True)
    no_browser = args.no_browser or os.environ.get("PARAKEET_UI_NO_BROWSER", "").strip().lower() in ("1", "true", "yes")
    if not no_browser:
        try:
            webbrowser.open(server.url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping parakeet-batch UI...", file=sys.stderr)
    finally:
        try:
            server.close()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
