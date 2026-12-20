"""Unit tests for parakeet_batch.ui.jobs (fake engine + fake transcribe; no native library)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

import pytest

from parakeet_batch import cli
from parakeet_batch.ui.jobs import JobError, JobManager, JobSpec, LogBuffer, UploadStore


class FakeEngine:
    def __init__(self, model_path: Path) -> None:
        self.model_path = model_path
        self.closed = False

    def close(self) -> None:
        self.closed = True


class Harness:
    """A JobManager wired to fakes that record what happened."""

    def __init__(self, fail_on: Optional[set[str]] = None, gate: Optional[threading.Event] = None) -> None:
        self.engines: list[FakeEngine] = []
        self.calls: list[tuple[str, FakeEngine]] = []
        self.snapshots: dict[str, list[tuple[str, float]]] = {}
        self.fail_on = fail_on or set()
        self.gate = gate
        self.jm = JobManager(engine_factory=self._factory, transcribe_fn=self._transcribe)

    def _factory(self, model_path: Path) -> FakeEngine:
        engine = FakeEngine(model_path)
        self.engines.append(engine)
        return engine

    def _transcribe(self, engine, path: Path, opts: cli.RunOptions, on_progress=None) -> list[Path]:
        self.calls.append((path.name, engine))
        if self.gate is not None:
            assert self.gate.wait(5), "test gate never opened"
        snaps = self.snapshots.setdefault(path.name, [])

        def step(stage: str, frac: float) -> None:
            on_progress(stage, frac)
            job = next(j for j in self.jm.list_jobs() if j["name"] == path.name and j["state"] not in ("done", "error"))
            snaps.append((job["state"], job["progress"]))

        step("decoding", 0.0)
        step("transcribing", 0.0)
        step("transcribing", 0.5)
        step("transcribing", 1.0)
        if path.name in self.fail_on:
            raise RuntimeError(f"ffmpeg failed decoding {path}: invalid data")
        step("writing", 1.0)
        outs = cli.output_paths_for(path, opts)
        outs[0].parent.mkdir(parents=True, exist_ok=True)
        for out in outs:
            out.write_text(f"transcript of {path.name}\n", encoding="utf-8")
        return outs


@pytest.fixture
def harness_factory():
    made: list[Harness] = []

    def make(**kw) -> Harness:
        h = Harness(**kw)
        made.append(h)
        return h

    yield make
    for h in made:
        if h.gate is not None:
            h.gate.set()
        h.jm.shutdown()


def _spec(tmp_path: Path, name: str, model: str = "a.gguf", **kw) -> JobSpec:
    src = tmp_path / "in" / name
    src.parent.mkdir(exist_ok=True)
    src.write_bytes(b"media")
    return JobSpec(src, tmp_path / model, tmp_path / "out", ["txt", "srt"], **kw)


def test_fifo_order_and_outputs(tmp_path: Path, harness_factory) -> None:
    h = harness_factory()
    ids = h.jm.submit([_spec(tmp_path, n) for n in ("one.mp3", "two.wav", "three.mp4")])
    assert ids == ["j1", "j2", "j3"]
    assert h.jm.wait_idle(5)
    assert [c[0] for c in h.calls] == ["one.mp3", "two.wav", "three.mp4"]
    jobs = h.jm.list_jobs()
    assert [j["id"] for j in jobs] == ids
    assert all(j["state"] == "done" and j["progress"] == 1.0 for j in jobs)
    out = (tmp_path / "out").resolve()
    assert jobs[0]["outputs"] == [str(out / "one.txt"), str(out / "one.srt")]
    assert jobs[0]["output_dir"] == str(tmp_path / "out")
    assert jobs[0]["elapsed_s"] is not None
    assert h.jm.busy is False


def test_progress_mapping_per_stage(tmp_path: Path, harness_factory) -> None:
    h = harness_factory()
    h.jm.submit([_spec(tmp_path, "talk.mp4")])
    assert h.jm.wait_idle(5)
    snaps = h.snapshots["talk.mp4"]
    states = [s for s, _ in snaps]
    progress = [p for _, p in snaps]
    assert states == ["decoding", "transcribing", "transcribing", "transcribing", "writing"]
    assert all(0.0 <= p <= 1.0 for p in progress)
    assert progress == sorted(progress)
    assert progress[0] == pytest.approx(0.0)
    assert progress[1] == pytest.approx(0.10)
    assert progress[2] == pytest.approx(0.525)
    assert progress[3] == pytest.approx(0.95)
    assert progress[4] == pytest.approx(1.0)


def test_engine_reused_and_reloaded_on_model_change(tmp_path: Path, harness_factory) -> None:
    h = harness_factory()
    h.jm.submit([_spec(tmp_path, "a1.mp3", "a.gguf"), _spec(tmp_path, "a2.mp3", "a.gguf")])
    h.jm.submit([_spec(tmp_path, "b1.mp3", "b.gguf")])
    assert h.jm.wait_idle(5)
    assert len(h.engines) == 2
    first, second = h.engines
    assert first.model_path == (tmp_path / "a.gguf").resolve()
    assert second.model_path == (tmp_path / "b.gguf").resolve()
    assert [c[1] for c in h.calls] == [first, first, second]
    assert first.closed is True  # old engine closed when the model changed
    assert second.closed is False
    h.jm.shutdown()
    assert second.closed is True  # and the current one on shutdown


def test_exception_marks_error_and_worker_continues(tmp_path: Path, harness_factory) -> None:
    h = harness_factory(fail_on={"bad.mp3"})
    h.jm.submit([_spec(tmp_path, "bad.mp3"), _spec(tmp_path, "good.mp3")])
    assert h.jm.wait_idle(5)
    bad, good = h.jm.list_jobs()
    assert bad["state"] == "error"
    assert "invalid data" in bad["message"]
    assert bad["outputs"] == []
    assert good["state"] == "done"
    assert (tmp_path / "out" / "good.txt").is_file()


def test_engine_load_failure_is_an_error_not_a_crash(tmp_path: Path) -> None:
    attempts: list[Path] = []

    def factory(path: Path):
        attempts.append(path)
        if len(attempts) == 1:
            raise RuntimeError("failed to load model: unsupported architecture")
        return FakeEngine(path)

    jm = JobManager(engine_factory=factory, transcribe_fn=lambda e, p, o, on_progress=None: [])
    try:
        jm.submit([_spec(tmp_path, "x.mp3"), _spec(tmp_path, "y.mp3")])
        assert jm.wait_idle(5)
        x, y = jm.list_jobs()
        assert x["state"] == "error" and "unsupported architecture" in x["message"]
        assert y["state"] == "done"
        assert len(attempts) == 2  # the failed load was not cached
    finally:
        jm.shutdown()


def test_upload_cleanup_and_error_message_uses_display_name(tmp_path: Path, harness_factory) -> None:
    h = harness_factory(fail_on={"clip.mp4"})
    store = UploadStore(tmp_path / "uploads")
    ok_id, ok_path = store.new_path("song.mp3")
    ok_path.write_bytes(b"audio")
    bad_id, bad_path = store.new_path("clip.mp4")
    bad_path.write_bytes(b"video")
    out = tmp_path / "out"
    h.jm.submit([
        JobSpec(ok_path, tmp_path / "m.gguf", out, ["txt"], name="song.mp3", cleanup_dir=ok_path.parent),
        JobSpec(bad_path, tmp_path / "m.gguf", out, ["txt"], name="clip.mp4", cleanup_dir=bad_path.parent),
    ])
    assert h.jm.wait_idle(5)
    ok, bad = h.jm.list_jobs()
    assert ok["state"] == "done" and ok["source"] is None
    assert (out / "song.txt").is_file()
    assert bad["state"] == "error"
    assert "clip.mp4" in bad["message"]
    assert str(tmp_path / "uploads") not in bad["message"]
    assert not ok_path.parent.exists() and not bad_path.parent.exists()


def test_cancel_queued_job(tmp_path: Path, harness_factory) -> None:
    gate = threading.Event()
    h = harness_factory(gate=gate)
    upload_dir = tmp_path / "up"
    upload_dir.mkdir()
    ids = h.jm.submit([_spec(tmp_path, "first.mp3"), _spec(tmp_path, "second.mp3", cleanup_dir=upload_dir)])
    for _ in range(200):  # wait until the worker has picked up the first job
        if h.calls:
            break
        threading.Event().wait(0.01)
    assert h.calls and h.calls[0][0] == "first.mp3"

    with pytest.raises(JobError) as running:
        h.jm.cancel(ids[0])
    assert running.value.status == 409
    cancelled = h.jm.cancel(ids[1])
    assert cancelled["state"] == "cancelled"
    assert not upload_dir.exists()
    with pytest.raises(JobError) as unknown:
        h.jm.cancel("j999")
    assert unknown.value.status == 404

    gate.set()
    assert h.jm.wait_idle(5)
    assert [c[0] for c in h.calls] == ["first.mp3"]  # cancelled job never ran
    states = {j["id"]: j["state"] for j in h.jm.list_jobs()}
    assert states == {ids[0]: "done", ids[1]: "cancelled"}
    with pytest.raises(JobError) as finished:
        h.jm.cancel(ids[0])
    assert finished.value.status == 409


def test_clear_finished_and_known_paths(tmp_path: Path, harness_factory) -> None:
    h = harness_factory()
    h.jm.submit([_spec(tmp_path, "a.mp3")])
    assert h.jm.wait_idle(5)
    known = h.jm.known_paths()
    assert tmp_path / "out" in known
    assert (tmp_path / "out").resolve() / "a.txt" in known
    h.jm.clear_finished()
    assert h.jm.list_jobs() == []
    assert h.jm.known_paths() == set()


def test_shutdown_cancels_queued_and_rejects_new(tmp_path: Path, harness_factory) -> None:
    gate = threading.Event()
    h = harness_factory(gate=gate)
    queued_upload = tmp_path / "queued-upload"
    queued_upload.mkdir()
    h.jm.submit([_spec(tmp_path, "running.mp3"), _spec(tmp_path, "waiting.mp3", cleanup_dir=queued_upload)])
    for _ in range(200):
        if h.calls:
            break
        threading.Event().wait(0.01)
    gate.set()
    h.jm.shutdown(timeout=5)
    states = {j["name"]: j["state"] for j in h.jm.list_jobs()}
    assert states["waiting.mp3"] == "cancelled"
    assert not queued_upload.exists()
    with pytest.raises(JobError) as exc:
        h.jm.submit([_spec(tmp_path, "late.mp3")])
    assert exc.value.status == 503


def test_upload_store_lifecycle(tmp_path: Path) -> None:
    store = UploadStore(tmp_path / "uploads")
    uid, path = store.new_path("a.mp3")
    assert path.parent.parent == tmp_path / "uploads" and path.name == "a.mp3"
    path.write_bytes(b"x")
    assert store.peek(uid) is None  # not committed yet
    store.commit(uid, path)
    assert store.peek(uid) == path
    assert store.claim(uid) == path
    assert store.claim(uid) is None
    uid2, path2 = store.new_path("b.mp3")
    path2.write_bytes(b"y")
    store.discard(uid2)
    assert not path2.parent.exists()
    store.cleanup_all()
    assert not (tmp_path / "uploads").exists()


def test_preload_model_and_log_buffer(tmp_path: Path) -> None:
    logs = LogBuffer(maxlen=5)
    loads: list[Path] = []

    class BackendEngine(FakeEngine):
        backend_name = "MTL0"

    def factory(path: Path) -> BackendEngine:
        loads.append(path)
        if path.name == "broken.gguf":
            raise RuntimeError("corrupt model")
        return BackendEngine(path)

    jm = JobManager(engine_factory=factory, transcribe_fn=lambda e, p, o, on_progress=None: [], on_log=logs.append)
    try:
        assert jm.engine_status()["state"] == "idle"
        good = tmp_path / "good.gguf"
        good.write_bytes(b"GGUF")
        st = jm.preload_model(good)
        assert st["state"] == "loading"
        assert jm.wait_idle(5)
        st2 = jm.engine_status()
        assert st2["state"] == "loaded"
        assert st2["backend"] == "MTL0"
        assert st2["model_path"] == str(good.resolve())
        assert jm.is_model_loaded(good) is True

        # Preloading the already-loaded model is a no-op cache hit.
        st_cached = jm.preload_model(good)
        assert st_cached["state"] == "loaded"
        assert len(loads) == 1

        bad = tmp_path / "broken.gguf"
        bad.write_bytes(b"GGUF")
        jm.preload_model(bad)
        assert jm.wait_idle(5)
        st_err = jm.engine_status()
        assert st_err["state"] == "error"
        assert "corrupt model" in st_err["message"]
        assert jm.is_model_loaded(bad) is False

        batch = logs.since(0)
        assert batch["next"] >= len(batch["lines"]) > 0
        tail = logs.since(batch["next"])
        assert tail == {"lines": [], "next": batch["next"]}
    finally:
        jm.shutdown()
