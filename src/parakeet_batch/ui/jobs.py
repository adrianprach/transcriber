"""Job queue for the UI: one worker thread transcribing files in FIFO order.

The loaded engine is cached across jobs and only reloaded when the model changes.
Tests can inject ``engine_factory`` and ``transcribe_fn`` to run without the native library.
"""

from __future__ import annotations

from collections import deque
import queue
import shutil
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .. import cli

TERMINAL_STATES = frozenset({"done", "error", "cancelled"})

# (stage, start, span): overall per-file progress = start + fraction * span
_STAGE_RANGES = {
    "decoding": (0.0, 0.10),
    "transcribing": (0.10, 0.85),
    "writing": (0.95, 0.05),
}

EngineFactory = Callable[[Path], Any]
TranscribeFn = Callable[..., list]
LogFn = Callable[[str, str], None]


class LogBuffer:
    """Thread-safe ring buffer of timestamped activity log lines."""

    def __init__(self, maxlen: int = 500) -> None:
        self._lock = threading.Lock()
        self._lines: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._seq = 0

    def append(self, level: str, text: str) -> dict[str, Any]:
        clean = str(text).strip()
        if not clean:
            clean = level
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "t": round(time.time(), 3),
                "level": level,
                "text": clean,
            }
            self._lines.append(entry)
            return entry

    def since(self, after: int = 0) -> dict[str, Any]:
        with self._lock:
            lines = [entry for entry in self._lines if entry["seq"] > after]
            return {"lines": lines, "next": self._seq}


def _default_engine_factory(model_path: Path) -> Any:
    from ..engine import TranscribeEngine

    return TranscribeEngine(model_path, backend="auto")


class JobError(Exception):
    """A job request that cannot be honoured; ``status`` is the HTTP status to use."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class JobSpec:
    """What to transcribe and where: one input file with its run settings."""

    input_path: Path
    model_path: Path
    output_dir: Path
    formats: list[str]
    name: Optional[str] = None          # display name (defaults to input file name)
    source: Optional[str] = None        # real source path; None for uploads
    cleanup_dir: Optional[Path] = None  # temp upload dir to delete when the job ends


@dataclass
class Job:
    id: str
    spec: JobSpec
    created: float = field(default_factory=time.time)
    state: str = "queued"
    progress: float = 0.0
    message: Optional[str] = None
    outputs: list[str] = field(default_factory=list)
    duration_s: Optional[float] = None
    started: Optional[float] = None
    finished: Optional[float] = None

    def to_dict(self) -> dict[str, Any]:
        elapsed: Optional[float] = None
        if self.started is not None:
            elapsed = round((self.finished or time.time()) - self.started, 2)
        return {
            "id": self.id,
            "name": self.spec.name or self.spec.input_path.name,
            "source": self.spec.source,
            "state": self.state,
            "progress": round(self.progress, 4),
            "message": self.message,
            "outputs": list(self.outputs),
            "output_dir": str(self.spec.output_dir),
            "duration_s": self.duration_s,
            "elapsed_s": elapsed,
            "created": self.created,
        }


class JobManager:
    """FIFO queue of transcription jobs processed by a single background worker."""

    def __init__(
        self,
        engine_factory: Optional[EngineFactory] = None,
        transcribe_fn: Optional[TranscribeFn] = None,
        on_log: Optional[LogFn] = None,
    ) -> None:
        self._engine_factory = engine_factory or _default_engine_factory
        self._transcribe_fn = transcribe_fn or cli.transcribe_one
        self._on_log = on_log
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._counter = 0
        self._queue: "queue.Queue[Optional[tuple[str, Any]]]" = queue.Queue()
        self._pending_loads = 0
        self._idle = threading.Event()
        self._idle.set()
        self._engine: Any = None
        self._engine_key: Optional[tuple[str, str]] = None
        self._engine_status: dict[str, Any] = {
            "model_path": None,
            "state": "idle",
            "message": None,
            "backend": None,
            "load_s": None,
        }
        self._stopped = False
        self._worker = threading.Thread(target=self._run, name="parakeet-ui-worker", daemon=True)
        self._worker.start()

    def set_log_callback(self, on_log: Optional[LogFn]) -> None:
        self._on_log = on_log

    def _log(self, level: str, text: str) -> None:
        cb = self._on_log
        if cb is not None:
            cb(level, text)

    def engine_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._engine_status)

    def is_model_loaded(self, model_path: Path) -> bool:
        resolved = str(Path(model_path).expanduser().resolve())
        with self._lock:
            return (
                self._engine_status["state"] == "loaded"
                and self._engine_status["model_path"] == resolved
            )

    def preload_model(self, model_path: Path) -> dict[str, Any]:
        """Queue loading ``model_path`` on the worker thread and return current engine status."""
        resolved = Path(model_path).expanduser().resolve()
        resolved_str = str(resolved)
        with self._lock:
            if self._stopped:
                raise JobError("The server is shutting down.", 503)
            if (
                self._engine_status["state"] == "loaded"
                and self._engine_status["model_path"] == resolved_str
            ):
                return dict(self._engine_status)
            if (
                self._engine_status["state"] == "loading"
                and self._engine_status["model_path"] == resolved_str
                and self._pending_loads > 0
            ):
                return dict(self._engine_status)
            self._engine_status = {
                "model_path": resolved_str,
                "state": "loading",
                "message": None,
                "backend": None,
                "load_s": None,
            }
            self._pending_loads += 1
            self._idle.clear()
            snap = dict(self._engine_status)
        self._queue.put(("load", resolved))
        return snap

    # ----- public API (thread-safe) -----

    def submit(self, specs: list[JobSpec]) -> list[str]:
        """Queue one job per spec and return their ids."""
        ids: list[str] = []
        queued_names: list[str] = []
        with self._lock:
            if self._stopped:
                raise JobError("The server is shutting down.", 503)
            for spec in specs:
                self._counter += 1
                job = Job(id=f"j{self._counter}", spec=spec)
                self._jobs[job.id] = job
                self._order.append(job.id)
                ids.append(job.id)
                queued_names.append(spec.name or spec.input_path.name)
            self._idle.clear()
        for job_id in ids:
            self._queue.put(("job", job_id))
        for name in queued_names:
            self._log("info", f"Queued: {name}")
        return ids

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._jobs[j].to_dict() for j in self._order]

    def get(self, job_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    @property
    def busy(self) -> bool:
        with self._lock:
            return any(j.state not in TERMINAL_STATES for j in self._jobs.values())

    def cancel(self, job_id: str) -> dict[str, Any]:
        """Cancel a queued job. Raises JobError (404 unknown, 409 running/finished)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                raise JobError("No such job.", 404)
            if job.state == "cancelled":
                return job.to_dict()
            if job.state in ("done", "error"):
                raise JobError("This file has already finished.", 409)
            if job.state != "queued":
                raise JobError("This file is already being transcribed and can't be stopped.", 409)
            job.state = "cancelled"
            job.finished = time.time()
            cleanup = job.spec.cleanup_dir
            name = job.spec.name or job.spec.input_path.name
            result = job.to_dict()
        _remove_dir(cleanup)
        self._log("warn", f"Cancelled: {name}")
        return result

    def clear_finished(self) -> None:
        """Forget all done/error/cancelled jobs."""
        with self._lock:
            self._order = [j for j in self._order if self._jobs[j].state not in TERMINAL_STATES]
            self._jobs = {j: self._jobs[j] for j in self._order}

    def known_paths(self) -> set[Path]:
        """Output folders and output files of all jobs (for the /api/open allow-list)."""
        with self._lock:
            paths: set[Path] = set()
            for job in self._jobs.values():
                paths.add(job.spec.output_dir)
                paths.update(Path(p) for p in job.outputs)
            return paths

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        """Block until no job is queued or running (mainly for tests)."""
        return self._idle.wait(timeout)

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the worker; close the engine if no job is mid-flight; delete queued uploads."""
        with self._lock:
            self._stopped = True
            leftovers = [j.spec.cleanup_dir for j in self._jobs.values() if j.state == "queued"]
            for j in self._jobs.values():
                if j.state == "queued":
                    j.state = "cancelled"
        self._queue.put(None)
        self._worker.join(timeout)
        for d in leftovers:
            _remove_dir(d)
        if not self._worker.is_alive():
            self._close_engine()

    # ----- worker -----

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            kind, payload = item
            if kind == "load":
                try:
                    with self._lock:
                        stopped = self._stopped
                    if not stopped:
                        self._load_engine(Path(payload))
                except Exception:
                    pass
                finally:
                    with self._lock:
                        self._pending_loads = max(0, self._pending_loads - 1)
            else:
                job_id = payload
                with self._lock:
                    job = self._jobs.get(job_id)
                    runnable = job is not None and job.state == "queued" and not self._stopped
                    if runnable:
                        job.started = time.time()
                if runnable:
                    self._process(job)
            with self._lock:
                if (
                    self._queue.empty()
                    and self._pending_loads == 0
                    and not any(j.state not in TERMINAL_STATES for j in self._jobs.values())
                ):
                    self._idle.set()

    def _set(self, job: Job, **changes: Any) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(job, key, value)

    def _process(self, job: Job) -> None:
        spec = job.spec
        display_name = spec.name or spec.input_path.name
        last_stage: Optional[str] = None
        try:
            engine = self._get_engine(job)
            opts = cli.RunOptions(
                model_path=spec.model_path,
                output_dir=spec.output_dir,
                formats=list(spec.formats),
                quiet=True,
            )

            def on_progress(stage: str, fraction: float) -> None:
                nonlocal last_stage
                start, span = _STAGE_RANGES.get(stage, (0.0, 0.0))
                self._set(job, state=stage, progress=start + span * max(0.0, min(1.0, fraction)))
                if stage != last_stage:
                    last_stage = stage
                    if stage == "decoding":
                        self._log("info", f"Decoding audio: {display_name}")
                    elif stage == "transcribing":
                        self._log("info", f"Transcribing: {display_name}")

            written = self._transcribe_fn(engine, spec.input_path, opts, on_progress=on_progress)
            finished_at = time.time()
            self._set(
                job,
                state="done",
                progress=1.0,
                outputs=[str(p) for p in written],
                finished=finished_at,
            )
            elapsed = (finished_at - job.started) if job.started is not None else 0.0
            out_names = ", ".join(Path(p).name for p in written)
            self._log("ok", f"Done: {display_name} -> {out_names} ({elapsed:.1f}s)")
        except BaseException as exc:  # never let one file kill the worker
            message = str(exc).strip() or exc.__class__.__name__
            if spec.cleanup_dir is not None:  # uploads: show the file name, not the temp path
                message = message.replace(str(spec.input_path), display_name)
            self._set(job, state="error", message=message, finished=time.time())
            self._log("error", f"Error ({display_name}): {message}")
            if not isinstance(exc, Exception):
                raise
        finally:
            _remove_dir(spec.cleanup_dir)

    def _load_engine(self, model_path: Path) -> Any:
        resolved = Path(model_path).expanduser().resolve()
        resolved_str = str(resolved)
        key = (resolved_str, "auto")
        if self._engine is not None and self._engine_key == key:
            return self._engine
        self._close_engine()
        with self._lock:
            self._engine_status = {
                "model_path": resolved_str,
                "state": "loading",
                "message": None,
                "backend": None,
                "load_s": None,
            }
        self._log("info", f"Loading model: {resolved.name}")
        t0 = time.perf_counter()
        try:
            eng = self._engine_factory(resolved)
        except Exception as exc:
            msg = str(exc).strip() or exc.__class__.__name__
            with self._lock:
                self._engine_status = {
                    "model_path": resolved_str,
                    "state": "error",
                    "message": msg,
                    "backend": None,
                    "load_s": None,
                }
            self._log("error", f"Failed to load {resolved.name}: {msg}")
            raise
        load_s = round(time.perf_counter() - t0, 2)
        backend = getattr(eng, "backend_name", None) or "ready"
        self._engine = eng
        self._engine_key = key
        with self._lock:
            self._engine_status = {
                "model_path": resolved_str,
                "state": "loaded",
                "message": None,
                "backend": str(backend),
                "load_s": load_s,
            }
        self._log("ok", f"Loaded {resolved.name} ({backend}) in {load_s:.2f}s")
        return eng

    def _get_engine(self, job: Job) -> Any:
        resolved = Path(job.spec.model_path).expanduser().resolve()
        key = (str(resolved), "auto")
        if self._engine is not None and self._engine_key == key:
            return self._engine
        self._set(job, state="loading_model", progress=0.0)
        return self._load_engine(resolved)

    def _close_engine(self) -> None:
        engine, self._engine, self._engine_key = self._engine, None, None
        with self._lock:
            if self._engine_status["state"] == "loaded":
                self._engine_status = {
                    "model_path": None,
                    "state": "idle",
                    "message": None,
                    "backend": None,
                    "load_s": None,
                }
        if engine is not None and hasattr(engine, "close"):
            try:
                engine.close()
            except Exception:
                pass


def _remove_dir(path: Optional[Path]) -> None:
    if path is not None:
        shutil.rmtree(path, ignore_errors=True)


class UploadStore:
    """Temp files for browser uploads: ``<tempdir>/parakeet-batch-ui/<upload_id>/<name>``."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else Path(tempfile.gettempdir()) / "parakeet-batch-ui"
        self._lock = threading.Lock()
        self._pending: dict[str, Path] = {}  # upload_id -> file, not yet claimed by a job
        self._created: set[str] = set()

    def new_path(self, name: str) -> tuple[str, Path]:
        """Reserve a fresh upload id and return (id, file path to write)."""
        upload_id = uuid.uuid4().hex
        folder = self.root / upload_id
        folder.mkdir(parents=True, exist_ok=False)
        with self._lock:
            self._created.add(upload_id)
        return upload_id, folder / name

    def commit(self, upload_id: str, path: Path) -> None:
        with self._lock:
            self._pending[upload_id] = path

    def discard(self, upload_id: str) -> None:
        with self._lock:
            self._pending.pop(upload_id, None)
            self._created.discard(upload_id)
        _remove_dir(self.root / upload_id)

    def peek(self, upload_id: str) -> Optional[Path]:
        with self._lock:
            return self._pending.get(upload_id)

    def claim(self, upload_id: str) -> Optional[Path]:
        """Hand an upload over to a job (the job deletes it when it ends)."""
        with self._lock:
            return self._pending.pop(upload_id, None)

    def cleanup_all(self) -> None:
        """Delete every upload this store created (used at shutdown)."""
        with self._lock:
            ids = list(self._created)
            self._created.clear()
            self._pending.clear()
        for upload_id in ids:
            _remove_dir(self.root / upload_id)
        try:
            self.root.rmdir()  # only if empty (another server may share it)
        except OSError:
            pass
