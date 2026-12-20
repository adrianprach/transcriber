"""Background download manager for the local UI."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from .. import catalog as cat

LogFn = Callable[[str, str], None]
DoneFn = Callable[[cat.CatalogModel, Path, bool], None]


class DownloadManagerError(Exception):
    """HTTP-friendly error raised by DownloadManager."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class _DownloadTask:
    id: str
    entry: cat.CatalogModel
    load: bool
    state: str = "downloading"
    bytes_done: int = 0
    bytes_total: int = 0
    speed_bps: Optional[float] = None
    eta_s: Optional[float] = None
    resumed_from: int = 0
    path: Optional[str] = None
    message: Optional[str] = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    thread: Optional[threading.Thread] = None

    def to_dict(self) -> dict[str, Any]:
        total = max(0, self.bytes_total)
        progress = 1.0 if self.state == "done" else (
            min(1.0, self.bytes_done / total) if total > 0 else 0.0
        )
        return {
            "id": self.id,
            "model_id": self.entry.id,
            "name": self.entry.name,
            "state": self.state,
            "bytes_done": self.bytes_done,
            "bytes_total": total,
            "progress": round(progress, 4),
            "speed_bps": round(self.speed_bps, 1) if self.speed_bps is not None else None,
            "eta_s": round(self.eta_s, 1) if self.eta_s is not None else None,
            "resumed_from": self.resumed_from,
            "path": self.path,
            "message": self.message,
        }


class DownloadManager:
    """Runs catalog model downloads on daemon threads and tracks progress."""

    def __init__(
        self,
        *,
        models_dir: Optional[Path] = None,
        catalog: Sequence[cat.CatalogModel] = cat.CATALOG,
        base_url: Optional[str] = None,
        on_log: Optional[LogFn] = None,
        on_done: Optional[DoneFn] = None,
    ) -> None:
        self.models_dir = (models_dir if models_dir is not None else cat.default_models_dir()).expanduser()
        self.catalog = tuple(catalog)
        self.base_url = base_url
        self._on_log = on_log
        self._on_done = on_done
        self._lock = threading.Lock()
        self._tasks: dict[str, _DownloadTask] = {}
        self._order: list[str] = []
        self._counter = 0

    def _log(self, level: str, text: str) -> None:
        if self._on_log is not None:
            self._on_log(level, text)

    def start(
        self,
        model_id: str,
        *,
        load: bool = True,
        existing_local: Optional[Path] = None,
    ) -> dict[str, Any]:
        entry = cat.get_catalog_model(model_id, self.catalog)
        if entry is None:
            raise DownloadManagerError(404, f"Unknown model id: {model_id}")

        with self._lock:
            for existing_task in self._tasks.values():
                if existing_task.entry.id == model_id and existing_task.state in ("downloading", "verifying"):
                    return existing_task.to_dict()

        local = existing_local if existing_local is not None and existing_local.is_file() else (
            self.models_dir / entry.filename if (self.models_dir / entry.filename).is_file() else None
        )
        if local is not None:
            with self._lock:
                self._counter += 1
                sz = local.stat().st_size
                task = _DownloadTask(
                    id=f"d{self._counter}",
                    entry=entry,
                    load=load,
                    state="done",
                    bytes_done=sz,
                    bytes_total=sz,
                    path=str(local),
                )
                self._tasks[task.id] = task
                self._order.append(task.id)
                snap = task.to_dict()
            self._log("info", f"Model already on disk: {local.name}")
            if self._on_done is not None:
                self._on_done(entry, local, load)
            return snap

        with self._lock:
            self._counter += 1
            prior = cat.partial_size(self.models_dir, entry)
            task = _DownloadTask(
                id=f"d{self._counter}",
                entry=entry,
                load=load,
                state="downloading",
                bytes_done=prior,
                bytes_total=entry.size_bytes,
                resumed_from=prior,
            )
            self._tasks[task.id] = task
            self._order.append(task.id)
            thread = threading.Thread(
                target=self._run,
                args=(task,),
                name=f"parakeet-dl-{task.id}",
                daemon=True,
            )
            task.thread = thread
            snap = task.to_dict()

        thread.start()
        return snap

    def _run(self, task: _DownloadTask) -> None:
        entry = task.entry
        if task.resumed_from > 0:
            self._log("info", f"Resuming download: {entry.filename} from {task.resumed_from} bytes")
        else:
            self._log("info", f"Downloading model: {entry.filename}")

        def on_state(state: str) -> None:
            with self._lock:
                if task.state != "cancelled":
                    task.state = state
            if state == "verifying":
                self._log("info", f"Verifying {entry.filename}...")

        def on_progress(
            done: int,
            total: int,
            speed_bps: Optional[float],
            eta_s: Optional[float],
            resumed_from: int,
        ) -> None:
            with self._lock:
                task.bytes_done = done
                task.bytes_total = total
                task.speed_bps = speed_bps
                task.eta_s = eta_s
                task.resumed_from = resumed_from

        try:
            saved = cat.download_model(
                entry,
                dest_dir=self.models_dir,
                base_url=self.base_url,
                cancel_event=task.cancel_event,
                on_progress=on_progress,
                on_state=on_state,
            )
        except cat.DownloadCancelled as exc:
            with self._lock:
                task.state = "cancelled"
                task.message = str(exc)
                task.speed_bps = None
                task.eta_s = None
            self._log("warn", f"Download cancelled: {entry.filename}")
            return
        except Exception as exc:
            msg = str(exc).strip() or exc.__class__.__name__
            with self._lock:
                task.state = "error"
                task.message = msg
                task.speed_bps = None
                task.eta_s = None
            self._log("error", f"Download failed ({entry.filename}): {msg}")
            return

        with self._lock:
            task.state = "done"
            task.path = str(saved)
            task.speed_bps = None
            task.eta_s = 0.0
        self._log("ok", f"Downloaded {saved.name} to {saved}")
        if self._on_done is not None:
            try:
                self._on_done(entry, saved, task.load)
            except Exception as exc:
                self._log("error", f"Failed to register {saved.name}: {exc}")

    def list_downloads(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._tasks[tid].to_dict() for tid in self._order]

    def cancel(self, download_id: str) -> dict[str, Any]:
        with self._lock:
            task = self._tasks.get(download_id)
            if task is None:
                raise DownloadManagerError(404, "No such download.")
            if task.state in ("downloading", "verifying"):
                task.cancel_event.set()
                task.state = "cancelled"
                task.message = "Download cancelled."
                task.speed_bps = None
                task.eta_s = None
            return task.to_dict()

    def discard_partial(self, model_id: str) -> None:
        entry = cat.get_catalog_model(model_id, self.catalog)
        if entry is None:
            raise DownloadManagerError(404, f"Unknown model id: {model_id}")
        with self._lock:
            for task in self._tasks.values():
                if task.entry.id == model_id and task.state in ("downloading", "verifying"):
                    raise DownloadManagerError(409, "Cancel the active download before discarding partial data.")
        part = cat.partial_path(self.models_dir, entry)
        try:
            part.unlink(missing_ok=True)
        except OSError as exc:
            raise DownloadManagerError(500, f"Could not remove partial file: {exc}") from exc
        self._log("info", f"Discarded partial download for {entry.filename}")

    def wait_all(self, timeout: float = 5.0) -> bool:
        import time

        end = time.monotonic() + timeout
        while True:
            with self._lock:
                threads = [t.thread for t in self._tasks.values() if t.thread is not None and t.thread.is_alive()]
            if not threads:
                return True
            remaining = end - time.monotonic()
            if remaining <= 0:
                return False
            threads[0].join(min(0.1, remaining))

    def shutdown(self, timeout: float = 2.0) -> None:
        with self._lock:
            tasks = list(self._tasks.values())
            for task in tasks:
                if task.state in ("downloading", "verifying"):
                    task.cancel_event.set()
        for task in tasks:
            if task.thread is not None and task.thread.is_alive():
                task.thread.join(timeout)
