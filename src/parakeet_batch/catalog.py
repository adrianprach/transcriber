"""Curated GGUF ASR model catalog and resumable stdlib downloader."""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional, Sequence

from .config import save_model_choice
from .models import _format_size

ENV_MODELS_DIR = "PARAKEET_MODELS_DIR"
DEFAULT_MODEL_ID = "parakeet-unified-en-0.6b-q8_0"
_CHUNK_SIZE = 256 * 1024  # 256 KiB
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


class DownloadError(RuntimeError):
    """User-facing error raised when a model download fails."""


class DownloadCancelled(DownloadError):
    """Raised when a model download is cancelled by the user."""


@dataclasses.dataclass(frozen=True)
class CatalogModel:
    """Curated supported GGUF speech-recognition model entry."""

    id: str
    name: str
    architecture: str
    languages: str
    description: str
    repo: str
    filename: str
    size_bytes: int
    recommended: bool = False
    url: Optional[str] = None

    def download_url(self, base_url: Optional[str] = None) -> str:
        if base_url:
            return f"{base_url.rstrip('/')}/{self.filename}"
        if self.url:
            return self.url
        return f"https://huggingface.co/{self.repo}/resolve/main/{self.filename}?download=true"

    def to_dict(
        self,
        *,
        local_path: Optional[Path] = None,
        partial_bytes: int = 0,
    ) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "architecture": self.architecture,
            "languages": self.languages,
            "description": self.description,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "size": _format_size(self.size_bytes),
            "recommended": self.recommended,
            "local_path": str(local_path) if local_path is not None else None,
            "partial_bytes": max(0, int(partial_bytes)),
        }


# Exact filenames and byte sizes from transcribe.cpp/catalog/*.json.
CATALOG: tuple[CatalogModel, ...] = (
    CatalogModel(
        id="parakeet-unified-en-0.6b-q8_0",
        name="Parakeet Unified EN 0.6B (Q8_0)",
        architecture="parakeet",
        languages="English",
        description="Best accuracy & speed for English (recommended).",
        repo="handy-computer/parakeet-unified-en-0.6b-gguf",
        filename="parakeet-unified-en-0.6b-Q8_0.gguf",
        size_bytes=731357568,
        recommended=True,
    ),
    CatalogModel(
        id="parakeet-unified-en-0.6b-q4_k_m",
        name="Parakeet Unified EN 0.6B (Q4_K_M)",
        architecture="parakeet",
        languages="English",
        description="Smaller English model with near-identical accuracy.",
        repo="handy-computer/parakeet-unified-en-0.6b-gguf",
        filename="parakeet-unified-en-0.6b-Q4_K_M.gguf",
        size_bytes=477274496,
    ),
    CatalogModel(
        id="parakeet-tdt-0.6b-v3-q8_0",
        name="Parakeet TDT 0.6B v3 (Q8_0)",
        architecture="parakeet",
        languages="25 European languages",
        description="Fast multilingual Parakeet covering English + 24 European languages.",
        repo="handy-computer/parakeet-tdt-0.6b-v3-gguf",
        filename="parakeet-tdt-0.6b-v3-Q8_0.gguf",
        size_bytes=739508576,
    ),
    CatalogModel(
        id="whisper-large-v3-turbo-q8_0",
        name="Whisper Large v3 Turbo (Q8_0)",
        architecture="whisper",
        languages="99 languages",
        description="Broad multilingual coverage across 99 languages.",
        repo="handy-computer/whisper-large-v3-turbo-gguf",
        filename="whisper-large-v3-turbo-Q8_0.gguf",
        size_bytes=886381728,
    ),
    CatalogModel(
        id="sensevoice-small-q8_0",
        name="SenseVoice Small (Q8_0)",
        architecture="sensevoice",
        languages="ZH, EN, JA, KO, YUE",
        description="Compact, fast model for Chinese, English, Japanese, Korean & Cantonese.",
        repo="handy-computer/SenseVoiceSmall-gguf",
        filename="SenseVoiceSmall-Q8_0.gguf",
        size_bytes=252684608,
    ),
)

ProgressCallback = Callable[[int, int, Optional[float], Optional[float], int], None]
StateCallback = Callable[[str], None]


def default_models_dir() -> Path:
    """Return the models download folder (already scanned by model discovery)."""
    env_val = os.environ.get(ENV_MODELS_DIR, "").strip()
    if env_val:
        return Path(env_val).expanduser()
    return Path.home() / ".local" / "share" / "models" / "parakeet-batch"


def get_catalog_model(
    model_id: str,
    catalog: Sequence[CatalogModel] = CATALOG,
) -> Optional[CatalogModel]:
    for entry in catalog:
        if entry.id == model_id:
            return entry
    return None


def match_catalog_id(
    path: Path,
    catalog: Sequence[CatalogModel] = CATALOG,
) -> Optional[str]:
    name_lower = path.name.lower()
    for entry in catalog:
        if entry.filename.lower() == name_lower:
            return entry.id
    return None


def partial_path(dest_dir: Path, entry: CatalogModel) -> Path:
    return dest_dir / f"{entry.filename}.part"


def partial_size(dest_dir: Path, entry: CatalogModel) -> int:
    part = partial_path(dest_dir, entry)
    try:
        return part.stat().st_size if part.is_file() else 0
    except OSError:
        return 0


def _parse_int_header(value: Optional[str]) -> Optional[int]:
    if not value:
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def _parse_content_range_total(header: Optional[str]) -> Optional[int]:
    if not header:
        return None
    match = _CONTENT_RANGE_RE.match(header.strip())
    if not match:
        return None
    total_raw = match.group(3)
    if total_raw == "*":
        return None
    return int(total_raw)


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _is_valid_gguf_header(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"GGUF"
    except OSError:
        return False


def download_model(
    entry: CatalogModel,
    dest_dir: Optional[Path] = None,
    *,
    base_url: Optional[str] = None,
    force: bool = False,
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[ProgressCallback] = None,
    on_state: Optional[StateCallback] = None,
    timeout: float = 30.0,
) -> Path:
    """Download a catalog model into ``dest_dir`` with HTTP Range resume and GGUF verification."""
    target_dir = (dest_dir if dest_dir is not None else default_models_dir()).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    final_path = target_dir / entry.filename
    part = partial_path(target_dir, entry)

    if final_path.is_file() and not force:
        if on_progress is not None:
            sz = final_path.stat().st_size
            on_progress(sz, sz, None, 0.0, 0)
        return final_path

    url = entry.download_url(base_url=base_url)
    retried_416 = False

    while True:
        existing = 0
        if not force and part.is_file():
            try:
                existing = part.stat().st_size
            except OSError:
                existing = 0
        elif force and part.exists():
            _unlink_quiet(part)

        headers = {"User-Agent": "parakeet-batch/0.1"}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"

        req = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and existing > 0 and not retried_416:
                _unlink_quiet(part)
                retried_416 = True
                continue
            raise DownloadError(
                f"Download failed (HTTP {exc.code}): {exc.reason or 'server rejected the request'}."
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise DownloadError(
                f"No network connection or download server unreachable: {reason}"
            ) from exc

        with resp:
            status = getattr(resp, "status", 200)
            content_length = _parse_int_header(resp.headers.get("Content-Length"))
            content_range_total = _parse_content_range_total(resp.headers.get("Content-Range"))

            if existing > 0 and status == 206:
                mode = "ab"
                resumed_from = existing
                bytes_done = existing
                exact_total = content_range_total if content_range_total is not None else (
                    existing + content_length if content_length is not None else None
                )
            else:
                mode = "wb"
                resumed_from = 0
                bytes_done = 0
                exact_total = content_length

            bytes_total = exact_total if exact_total and exact_total > 0 else entry.size_bytes
            if on_state is not None:
                on_state("downloading")
            if on_progress is not None:
                on_progress(bytes_done, bytes_total, None, None, resumed_from)

            started_at = time.monotonic()
            session_bytes = 0
            smoothed_bps: Optional[float] = None
            last_report = 0.0

            try:
                with part.open(mode) as fh:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise DownloadCancelled("Download cancelled.")
                        chunk = resp.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        fh.write(chunk)
                        n = len(chunk)
                        bytes_done += n
                        session_bytes += n

                        now = time.monotonic()
                        elapsed = now - started_at
                        if elapsed > 0.05:
                            instant_bps = session_bytes / elapsed
                            smoothed_bps = (
                                instant_bps
                                if smoothed_bps is None
                                else (0.3 * instant_bps + 0.7 * smoothed_bps)
                            )
                        eta_s: Optional[float] = None
                        if smoothed_bps and smoothed_bps > 0 and bytes_total > bytes_done:
                            eta_s = (bytes_total - bytes_done) / smoothed_bps
                        elif bytes_done >= bytes_total:
                            eta_s = 0.0

                        if on_progress is not None and (now - last_report >= 0.05 or bytes_done >= bytes_total):
                            last_report = now
                            on_progress(bytes_done, max(bytes_total, bytes_done), smoothed_bps, eta_s, resumed_from)
            except DownloadCancelled:
                if partial_size(target_dir, entry) == 0:
                    _unlink_quiet(part)
                raise
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if partial_size(target_dir, entry) == 0:
                    _unlink_quiet(part)
                reason = getattr(exc, "reason", exc)
                raise DownloadError(
                    f"Download interrupted ({reason}). Partial file kept so you can resume."
                ) from exc

        if exact_total is not None and bytes_done != exact_total:
            raise DownloadError(
                "Download ended early; partial file kept so you can resume."
            )

        if on_state is not None:
            on_state("verifying")
        if not _is_valid_gguf_header(part):
            _unlink_quiet(part)
            raise DownloadError(f"{entry.filename} is not a valid GGUF file.")

        os.replace(part, final_path)
        if on_progress is not None:
            final_size = final_path.stat().st_size
            on_progress(final_size, final_size, smoothed_bps, 0.0, resumed_from)
        return final_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parakeet-batch download-model",
        description="List or download a curated GGUF speech-recognition model.",
    )
    parser.add_argument(
        "model_id",
        nargs="?",
        default=DEFAULT_MODEL_ID,
        help=f"Catalog model ID (default: {DEFAULT_MODEL_ID})",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_models",
        help="List available catalog models and exit",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=None,
        dest="dest_dir",
        help="Destination folder (default: ~/.local/share/models/parakeet-batch or $PARAKEET_MODELS_DIR)",
    )
    parser.add_argument(
        "--set-default",
        action="store_true",
        help="Save the downloaded model as the default in config.json",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if the model file already exists",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=argparse.SUPPRESS,
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_models:
        dest = (args.dest_dir if args.dest_dir is not None else default_models_dir()).expanduser()
        print(f"Models folder: {dest}\n")
        for entry in CATALOG:
            tag = " [recommended]" if entry.recommended else ""
            status = " (on disk)" if (dest / entry.filename).is_file() else ""
            print(f"  {entry.id}{tag}{status}")
            print(f"      {entry.name} — {_format_size(entry.size_bytes)} — {entry.languages}")
            print(f"      {entry.description}")
        return 0

    entry = get_catalog_model(args.model_id)
    if entry is None:
        known = ", ".join(m.id for m in CATALOG)
        print(f"Error: unknown model {args.model_id!r}. Available: {known}", file=sys.stderr)
        return 1

    last_pct = [-10]

    def on_progress(done: int, total: int, bps: Optional[float], _eta: Optional[float], resumed: int) -> None:
        pct = int(min(100, (done * 100) // total)) if total > 0 else 0
        if pct >= last_pct[0] + 10 or done == total:
            last_pct[0] = pct
            resume_note = f" (resumed from {_format_size(resumed)})" if resumed > 0 and pct < 10 else ""
            speed_note = f" at {_format_size(int(bps))}/s" if bps and bps > 0 else ""
            print(
                f"Downloading {entry.filename}: {pct}% "
                f"({_format_size(done)} / {_format_size(total)}){speed_note}{resume_note}",
                file=sys.stderr,
                flush=True,
            )

    try:
        saved_path = download_model(
            entry,
            dest_dir=args.dest_dir,
            base_url=args.base_url,
            force=args.force,
            on_progress=on_progress,
        )
    except DownloadError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.set_default:
        cfg_path = save_model_choice(saved_path)
        print(f"Saved default model to {cfg_path}", file=sys.stderr)

    print(saved_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
