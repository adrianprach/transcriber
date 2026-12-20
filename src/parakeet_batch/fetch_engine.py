"""Download and verify prebuilt transcribe.cpp native libraries (stdlib only)."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Mapping, Sequence, TextIO

DEFAULT_VERSION = "0.6.0"
DEFAULT_BASE_URL = "https://github.com/handy-computer/transcribe.cpp/releases/download"
_CHUNK_SIZE = 1024 * 1024  # 1 MiB
_NATIVE_LIB_NAMES = ("libtranscribe.dylib", "libtranscribe.so", "transcribe.dll")


@dataclasses.dataclass(frozen=True)
class ReleaseAsset:
    """Pinned prebuilt release archive metadata."""

    platform: str
    sha256: str
    size: int


PINNED_RELEASES: dict[str, dict[str, ReleaseAsset]] = {
    "0.6.0": {
        "macos-arm64-metal": ReleaseAsset(
            platform="macos-arm64-metal",
            sha256="fd0449374270bf29e38669dbb503d9ab646b0ee6f04a6fff208f2e76c41bde2a",
            size=2823711,
        ),
        "macos-x86_64-cpu": ReleaseAsset(
            platform="macos-x86_64-cpu",
            sha256="0b5382a82b973c6d2bed58a6fb309af0eb863fc3296a220d5f548dc2c7c3967f",
            size=1913238,
        ),
        "linux-x86_64-cpu-vulkan": ReleaseAsset(
            platform="linux-x86_64-cpu-vulkan",
            sha256="6c5825c73f98f7413c66450fabb31e9c3213434f9491356aa78e09ea8964da6d",
            size=22614272,
        ),
        "linux-aarch64-cpu-vulkan": ReleaseAsset(
            platform="linux-aarch64-cpu-vulkan",
            sha256="22f68478b923c78cb3a9bd2e7a014dc3f978397db81cffc379d47c53299184f4",
            size=18271700,
        ),
        "windows-x86_64-cpu-vulkan": ReleaseAsset(
            platform="windows-x86_64-cpu-vulkan",
            sha256="d30604227513b5b6545544940806379b5d4e2349efd47265d4db6611cdab453f",
            size=18044508,
        ),
    },
}


class FetchEngineError(RuntimeError):
    """User-facing error raised by fetch_engine."""


class UnsupportedPlatformError(FetchEngineError):
    """Raised when no prebuilt archive exists for the current OS/architecture."""


class ExistingEngineError(FetchEngineError):
    """Raised when destination already contains libtranscribe and --force was not passed."""


class ChecksumError(FetchEngineError):
    """Raised when archive size or SHA-256 does not match the pinned manifest."""


class UnsafeArchiveError(FetchEngineError):
    """Raised when a tar archive attempts path traversal or unsafe member extraction."""


def default_dest_dir() -> Path:
    """Return the default destination directory (`src/parakeet_batch/_native`)."""
    return Path(__file__).resolve().parent / "_native"


def detect_platform(
    system: str | None = None,
    machine: str | None = None,
) -> str:
    """Map the current OS and CPU architecture to a prebuilt release platform key."""
    os_name = (system if system is not None else platform.system()).strip().lower()
    arch_raw = (machine if machine is not None else platform.machine()).strip().lower()

    arch_aliases = {
        "amd64": "x86_64",
        "x64": "x86_64",
        "x86-64": "x86_64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }
    arch = arch_aliases.get(arch_raw, arch_raw)

    mapping = {
        ("darwin", "arm64"): "macos-arm64-metal",
        ("darwin", "x86_64"): "macos-x86_64-cpu",
        ("linux", "x86_64"): "linux-x86_64-cpu-vulkan",
        ("linux", "arm64"): "linux-aarch64-cpu-vulkan",
        ("windows", "x86_64"): "windows-x86_64-cpu-vulkan",
    }
    key = mapping.get((os_name, arch))
    if key is None:
        supported = ", ".join(sorted(PINNED_RELEASES[DEFAULT_VERSION]))
        raise UnsupportedPlatformError(
            f"No prebuilt transcribe.cpp engine for {os_name or 'unknown'}/{arch_raw or 'unknown'}. "
            f"Supported prebuilt platforms: {supported}. "
            "You can build from source instead with ./scripts/build_engine.sh."
        )
    return key


def resolve_asset(
    *,
    version: str = DEFAULT_VERSION,
    platform_key: str | None = None,
    releases: Mapping[str, Mapping[str, ReleaseAsset]] = PINNED_RELEASES,
) -> ReleaseAsset:
    """Look up the pinned ReleaseAsset for a version and platform."""
    version_assets = releases.get(version)
    if version_assets is None:
        known = ", ".join(sorted(releases))
        raise FetchEngineError(
            f"Unsupported transcribe.cpp version {version!r}. Pinned version(s): {known}."
        )
    plat = platform_key or detect_platform()
    asset = version_assets.get(plat)
    if asset is None:
        supported = ", ".join(sorted(version_assets))
        raise UnsupportedPlatformError(
            f"No prebuilt transcribe.cpp {version} asset for platform {plat!r}. "
            f"Supported platforms: {supported}. "
            "You can build from source instead with ./scripts/build_engine.sh."
        )
    return asset


def asset_url(
    asset: ReleaseAsset,
    *,
    version: str = DEFAULT_VERSION,
    base_url: str = DEFAULT_BASE_URL,
) -> str:
    """Return the download URL for a pinned release asset."""
    base = base_url.rstrip("/")
    return f"{base}/v{version}/transcribe-native-{version}-{asset.platform}.tar.gz"


def find_existing_engine_lib(dest: Path) -> Path | None:
    """Return an existing libtranscribe binary in dest, if any."""
    if not dest.is_dir():
        return None
    for name in _NATIVE_LIB_NAMES:
        candidate = dest / name
        if candidate.is_file() or candidate.is_symlink():
            return candidate
    return None


def verify_archive(path: Path, expected_sha256: str, expected_size: int) -> None:
    """Verify archive byte size and SHA-256 digest before extracting."""
    if not path.is_file():
        raise FetchEngineError(f"Archive file not found: {path}")

    actual_size = path.stat().st_size
    if actual_size != expected_size:
        raise ChecksumError(
            f"Archive size mismatch for {path.name}: expected {expected_size} bytes, got {actual_size} bytes."
        )

    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
    actual_sha = hasher.hexdigest().lower()
    if actual_sha != expected_sha256.lower():
        raise ChecksumError(
            f"Archive SHA-256 mismatch for {path.name}: "
            f"expected {expected_sha256.lower()}, got {actual_sha}."
        )


def _validate_rel_posix_path(raw: str, *, label: str) -> PurePosixPath:
    if not raw:
        raise UnsafeArchiveError(f"Archive contains empty {label} path.")
    if "\\" in raw:
        raise UnsafeArchiveError(f"Archive contains unsafe backslash in {label}: {raw!r}")
    if raw.startswith("/"):
        raise UnsafeArchiveError(f"Archive contains absolute {label}: {raw!r}")
    # Reject Windows drive letters like C:foo
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        raise UnsafeArchiveError(f"Archive contains drive-qualified {label}: {raw!r}")
    p = PurePosixPath(raw)
    if p.is_absolute():
        raise UnsafeArchiveError(f"Archive contains absolute {label}: {raw!r}")
    parts = [part for part in p.parts if part != "."]
    if any(part == ".." for part in parts):
        raise UnsafeArchiveError(f"Archive contains path traversal ('..') in {label}: {raw!r}")
    return PurePosixPath(*parts) if parts else PurePosixPath(".")


def _common_top_level_dir(rel_paths: Sequence[PurePosixPath]) -> str | None:
    non_empty = [p for p in rel_paths if p != PurePosixPath(".") and p.parts]
    if not non_empty:
        return None
    first_components = {p.parts[0] for p in non_empty}
    if len(first_components) != 1:
        return None
    top = next(iter(first_components))
    # Only strip if every member is either the wrapper dir itself or nested under it.
    if any(len(p.parts) >= 2 for p in non_empty):
        return top
    return None


def _ensure_within(base: Path, target: Path, raw_name: str) -> None:
    base_res = base.resolve()
    target_res = target.resolve()
    try:
        target_res.relative_to(base_res)
    except ValueError as exc:
        raise UnsafeArchiveError(
            f"Archive member {raw_name!r} resolves outside destination directory."
        ) from exc


def safe_extract_tar_gz(archive_path: Path, stage_dir: Path) -> list[Path]:
    """Safely extract a .tar.gz archive into an empty staging directory.

    Strips a single common top-level wrapper directory (such as
    `transcribe-native-macos-arm64-metal/`) and blocks absolute paths, `..`,
    device/FIFO entries, and symlinks/hardlinks escaping `stage_dir`.
    """
    stage_dir.mkdir(parents=True, exist_ok=True)
    stage_res = stage_dir.resolve()
    extracted: list[Path] = []

    try:
        tf = tarfile.open(archive_path, mode="r:gz")
    except (tarfile.TarError, OSError) as exc:
        raise FetchEngineError(f"Could not read tar.gz archive {archive_path}: {exc}") from exc

    with tf:
        members = tf.getmembers()
        if not members:
            raise FetchEngineError(f"Archive is empty: {archive_path}")

        parsed: list[tuple[tarfile.TarInfo, PurePosixPath]] = []
        for member in members:
            if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
                raise UnsafeArchiveError(
                    f"Archive contains unsupported special file {member.name!r}."
                )
            if not (member.isdir() or member.isfile() or member.issym() or member.islnk()):
                raise UnsafeArchiveError(
                    f"Archive contains unsupported entry type for {member.name!r}."
                )
            rel = _validate_rel_posix_path(member.name, label="member path")
            parsed.append((member, rel))

        strip_prefix = _common_top_level_dir([rel for _, rel in parsed])

        def strip(p: PurePosixPath) -> PurePosixPath | None:
            if p == PurePosixPath("."):
                return None
            if strip_prefix is not None:
                if p.parts == (strip_prefix,):
                    return None
                if p.parts and p.parts[0] == strip_prefix:
                    return PurePosixPath(*p.parts[1:])
            return p

        # First pass: validate all destinations and links before writing anything.
        planned: list[tuple[tarfile.TarInfo, PurePosixPath]] = []
        for member, rel in parsed:
            stripped = strip(rel)
            if stripped is None or stripped == PurePosixPath("."):
                continue
            target = stage_res.joinpath(*stripped.parts)
            _ensure_within(stage_res, target, member.name)

            if member.issym():
                link_raw = member.linkname
                if not link_raw or link_raw.startswith("/") or "\\" in link_raw:
                    raise UnsafeArchiveError(
                        f"Archive contains unsafe symlink target {link_raw!r} for {member.name!r}."
                    )
                if len(link_raw) >= 2 and link_raw[1] == ":" and link_raw[0].isalpha():
                    raise UnsafeArchiveError(
                        f"Archive contains drive-qualified symlink target {link_raw!r} for {member.name!r}."
                    )
                link_target = (target.parent / link_raw).resolve()
                _ensure_within(stage_res, link_target, f"{member.name} -> {link_raw}")
            elif member.islnk():
                link_rel = _validate_rel_posix_path(member.linkname, label="hardlink target")
                link_stripped = strip(link_rel)
                if link_stripped is None or link_stripped == PurePosixPath("."):
                    raise UnsafeArchiveError(
                        f"Archive contains invalid hardlink target {member.linkname!r} for {member.name!r}."
                    )
                link_target = stage_res.joinpath(*link_stripped.parts)
                _ensure_within(stage_res, link_target, f"{member.name} => {member.linkname}")

            planned.append((member, stripped))

        # Second pass: create directories and extract regular files first, then links.
        deferred_links: list[tuple[tarfile.TarInfo, PurePosixPath]] = []
        for member, stripped in planned:
            target = stage_res.joinpath(*stripped.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    raise FetchEngineError(f"Failed to read archive member {member.name!r}.")
                with src_fh, target.open("wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, length=_CHUNK_SIZE)
                mode = member.mode & 0o777
                if mode:
                    target.chmod(mode)
                elif target.suffix in (".dylib",) or ".so" in target.name:
                    target.chmod(0o755)
                extracted.append(target)
            else:
                deferred_links.append((member, stripped))

        for member, stripped in deferred_links:
            target = stage_res.joinpath(*stripped.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            if member.issym():
                os.symlink(member.linkname, target)
                # Re-verify resolved symlink target after creation.
                _ensure_within(stage_res, target, member.name)
                extracted.append(target)
            elif member.islnk():
                link_rel = _validate_rel_posix_path(member.linkname, label="hardlink target")
                link_stripped = strip(link_rel)
                assert link_stripped is not None
                link_target = stage_res.joinpath(*link_stripped.parts)
                if not link_target.exists():
                    raise UnsafeArchiveError(
                        f"Hardlink target does not exist in archive: {member.linkname!r}."
                    )
                os.link(link_target, target)
                extracted.append(target)

    # Ensure shared libraries are readable and executable on POSIX.
    if os.name != "nt":
        for path in extracted:
            if path.is_file() and not path.is_symlink():
                if path.suffix == ".dylib" or ".so" in path.name:
                    cur = stat.S_IMODE(path.stat().st_mode)
                    path.chmod(cur | 0o755)

    return extracted


def _backup_existing_dir(dest: Path) -> Path:
    """Move all existing contents of dest into `<dest.parent>/<dest.name>.bak-<timestamp>/`."""
    ts = time.strftime("%Y%m%d-%H%M%S")
    backup = dest.parent / f"{dest.name}.bak-{ts}"
    counter = 1
    while backup.exists():
        backup = dest.parent / f"{dest.name}.bak-{ts}-{counter}"
        counter += 1
    backup.mkdir(parents=True, exist_ok=False)
    for child in list(dest.iterdir()):
        shutil.move(str(child), str(backup / child.name))
    return backup


def _download_to_file(
    url: str,
    dest_file: Path,
    *,
    expected_size: int | None = None,
    err_stream: TextIO = sys.stderr,
    timeout: float = 30.0,
) -> None:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "parakeet-batch-fetch-engine/0.1"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            downloaded = 0
            last_pct = -10
            with dest_file.open("wb") as fh:
                while True:
                    chunk = resp.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if expected_size and expected_size > 0:
                        pct = int(min(100, (downloaded * 100) // expected_size))
                        if pct >= last_pct + 20 or downloaded == expected_size:
                            last_pct = pct
                            print(
                                f"Downloading engine... {pct}% ({downloaded / 1e6:.1f}/{expected_size / 1e6:.1f} MB)",
                                file=err_stream,
                                flush=True,
                            )
    except urllib.error.HTTPError as exc:
        raise FetchEngineError(
            f"Could not download prebuilt engine from {url}: HTTP {exc.code} {exc.reason}. "
            "Check your network connection, pass --from-file <archive.tar.gz> for an offline install, "
            "or build from source with ./scripts/build_engine.sh."
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise FetchEngineError(
            f"Could not reach download server ({url}): {reason}. "
            "Check your internet connection, pass --from-file <archive.tar.gz> for an offline install, "
            "or build from source with ./scripts/build_engine.sh."
        ) from exc


def fetch_engine(
    *,
    dest: Path | None = None,
    version: str = DEFAULT_VERSION,
    platform_key: str | None = None,
    from_file: Path | None = None,
    force: bool = False,
    base_url: str = DEFAULT_BASE_URL,
    releases: Mapping[str, Mapping[str, ReleaseAsset]] = PINNED_RELEASES,
    err_stream: TextIO = sys.stderr,
) -> tuple[Path, Path | None]:
    """Download (or read from file), verify, and safely extract prebuilt engine libraries.

    Returns ``(installed_lib_path, backup_dir_or_none)``.
    """
    asset = resolve_asset(version=version, platform_key=platform_key, releases=releases)
    dest_dir = (dest if dest is not None else default_dest_dir()).expanduser().resolve()

    existing = find_existing_engine_lib(dest_dir)
    if existing is not None and not force:
        raise ExistingEngineError(
            f"Existing engine library already present at {existing}. "
            "Pass --force to replace it (existing files will be moved to a backup folder)."
        )

    url = asset_url(asset, version=version, base_url=base_url)
    dest_dir.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".fetch_engine_", dir=str(dest_dir.parent)) as tmp_root:
        tmp_path = Path(tmp_root)
        if from_file is not None:
            archive_path = Path(from_file).expanduser().resolve()
            if not archive_path.is_file():
                raise FetchEngineError(f"Offline archive file not found: {archive_path}")
            print(f"Using local archive: {archive_path}", file=err_stream, flush=True)
        else:
            archive_path = tmp_path / f"transcribe-native-{version}-{asset.platform}.tar.gz"
            print(
                f"Fetching transcribe.cpp {version} ({asset.platform}, {asset.size / 1e6:.1f} MB)...",
                file=err_stream,
                flush=True,
            )
            _download_to_file(
                url,
                archive_path,
                expected_size=asset.size,
                err_stream=err_stream,
            )

        print("Verifying archive size and SHA-256...", file=err_stream, flush=True)
        verify_archive(archive_path, asset.sha256, asset.size)

        stage_dir = tmp_path / "stage"
        safe_extract_tar_gz(archive_path, stage_dir)

        staged_lib = find_existing_engine_lib(stage_dir)
        if staged_lib is None:
            raise FetchEngineError(
                f"Archive did not contain a libtranscribe library ({', '.join(_NATIVE_LIB_NAMES)})."
            )

        backup_dir: Path | None = None
        if dest_dir.exists():
            if existing is not None or any(dest_dir.iterdir()):
                backup_dir = _backup_existing_dir(dest_dir)
                print(f"Backed up existing files to {backup_dir}", file=err_stream, flush=True)
        else:
            dest_dir.mkdir(parents=True, exist_ok=True)

        for child in list(stage_dir.iterdir()):
            shutil.move(str(child), str(dest_dir / child.name))

    installed_lib = find_existing_engine_lib(dest_dir)
    assert installed_lib is not None
    print(f"Installed transcribe.cpp {version} ({asset.platform}) to {dest_dir}", file=err_stream, flush=True)
    return installed_lib, backup_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="parakeet-batch fetch-engine",
        description=(
            "Download and verify prebuilt transcribe.cpp native libraries into src/parakeet_batch/_native/."
        ),
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=None,
        help="Destination directory (default: package _native/ directory)",
    )
    parser.add_argument(
        "--version",
        default=DEFAULT_VERSION,
        help=f"transcribe.cpp release version (default: {DEFAULT_VERSION})",
    )
    parser.add_argument(
        "--platform",
        dest="platform_key",
        default=None,
        help="Override target platform key (e.g. macos-arm64-metal, linux-x86_64-cpu-vulkan)",
    )
    parser.add_argument(
        "--from-file",
        type=Path,
        default=None,
        metavar="TGZ",
        help="Install from a local .tar.gz archive instead of downloading (still verifies SHA-256)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace an existing libtranscribe library (moves old files to _native.bak-<timestamp>/)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be fetched and where it would be installed without changing files",
    )
    parser.add_argument(
        "--print-url",
        action="store_true",
        help="Print the download URL for the resolved version/platform and exit",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        asset = resolve_asset(version=args.version, platform_key=args.platform_key)
        url = asset_url(asset, version=args.version)

        if args.print_url:
            print(url)
            return 0

        dest_dir = (args.dest if args.dest is not None else default_dest_dir()).expanduser().resolve()
        if args.dry_run:
            existing = find_existing_engine_lib(dest_dir)
            source = str(args.from_file.expanduser().resolve()) if args.from_file else url
            print(f"Version:  {args.version}")
            print(f"Platform: {asset.platform}")
            print(f"Source:   {source}")
            print(f"Size:     {asset.size} bytes")
            print(f"SHA-256:  {asset.sha256}")
            print(f"Dest:     {dest_dir}")
            if existing is not None:
                action = "would back up existing files and replace (--force)" if args.force else "would refuse to overwrite (pass --force)"
                print(f"Existing: {existing} ({action})")
            return 0

        installed_lib, _backup = fetch_engine(
            dest=args.dest,
            version=args.version,
            platform_key=args.platform_key,
            from_file=args.from_file,
            force=args.force,
        )
    except FetchEngineError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(installed_lib)
    return 0


if __name__ == "__main__":
    sys.exit(main())
