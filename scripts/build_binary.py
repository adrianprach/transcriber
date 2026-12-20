"""Build a single self-contained `parakeet-batch` executable for the current OS/CPU.

    uv run --with pyinstaller --with imageio-ffmpeg python scripts/build_binary.py

Steps: fetch the pinned prebuilt transcribe.cpp native libraries (or compile from source with
--build-engine), bundle a static ffmpeg (from imageio-ffmpeg, unless --no-ffmpeg), and freeze
everything (including the built drag-and-drop UI in src/parakeet_batch/ui/static) with
PyInstaller --onefile into dist/parakeet-batch-<os>-<arch>[.exe].
The binary starts the UI with `parakeet-batch-... ui`, or by itself when launched without a terminal.

PyInstaller cannot cross-compile: run this once on each platform you want to ship
(the GitHub Actions workflow in .github/workflows/build.yml does macOS, Linux, Windows).
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "src" / "parakeet_batch" / "_native"
ENGINE_SRC = ROOT / "transcribe.cpp"
IS_WIN = sys.platform == "win32"


def run(cmd: list[str], **kw) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def build_engine() -> None:
    if not IS_WIN:
        run(["bash", str(ROOT / "scripts" / "build_engine.sh")], env={**os.environ, "PORTABLE": "1"})
        return
    if not (ENGINE_SRC / ".git").is_dir():
        run(["git", "clone", "--depth", "1", "https://github.com/handy-computer/transcribe.cpp.git", str(ENGINE_SRC)])
    build_dir = ENGINE_SRC / "build"
    run([
        "cmake", "-S", str(ENGINE_SRC), "-B", str(build_dir),
        "-DTRANSCRIBE_BUILD_SHARED=ON", "-DTRANSCRIBE_BUILD_EXAMPLES=OFF",
        "-DTRANSCRIBE_BUILD_TESTS=OFF", "-DGGML_NATIVE=OFF",
    ])
    run(["cmake", "--build", str(build_dir), "--config", "Release", "--target", "transcribe", "-j"])
    shutil.rmtree(NATIVE, ignore_errors=True)
    NATIVE.mkdir(parents=True)
    dlls = [p for p in build_dir.rglob("*.dll") if "Release" in p.parts or p.parent.name == "bin"]
    if not any(p.name == "transcribe.dll" for p in dlls):
        sys.exit(f"transcribe.dll not found under {build_dir}")
    for dll in dlls:
        shutil.copy2(dll, NATIVE / dll.name)
        print(f"Staged {dll.name}")


def stage_ffmpeg() -> Path:
    import imageio_ffmpeg  # provided by `uv run --with imageio-ffmpeg`

    src = Path(imageio_ffmpeg.get_ffmpeg_exe())
    stage_dir = ROOT / "build" / "ffmpeg"
    shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True)
    dst = stage_dir / ("ffmpeg.exe" if IS_WIN else "ffmpeg")
    shutil.copy2(src, dst)
    dst.chmod(0o755)
    print(f"Bundling ffmpeg from {src}")
    return dst


def target_name() -> str:
    os_name = {"darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)
    arch = platform.machine().lower().replace("amd64", "x86_64").replace("aarch64", "arm64")
    return f"parakeet-batch-{os_name}-{arch}"


def fetch_prebuilt_engine() -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from parakeet_batch.fetch_engine import fetch_engine

    fetch_engine(dest=NATIVE, force=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build-engine", action="store_true", help="Compile transcribe.cpp from source instead of fetching prebuilt libraries")
    ap.add_argument("--skip-engine", action="store_true", help="Reuse already-staged native libraries")
    ap.add_argument("--no-ffmpeg", action="store_true", help="Don't bundle ffmpeg (use the system one)")
    args = ap.parse_args()

    if args.build_engine and args.skip_engine:
        ap.error("--build-engine and --skip-engine cannot be used together")
    if args.build_engine:
        build_engine()
    elif not args.skip_engine:
        fetch_prebuilt_engine()
    libs = [p for p in NATIVE.iterdir() if p.suffix in (".dylib", ".dll") or ".so" in p.name] if NATIVE.is_dir() else []
    if not libs:
        sys.exit(f"No native libraries in {NATIVE}; run without --skip-engine")

    sep = os.pathsep
    dest = "parakeet_batch/_native"
    pyi = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
        "--name", target_name(),
        "--paths", str(ROOT / "src"),
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "pyinstaller"),
        "--specpath", str(ROOT / "build" / "pyinstaller"),
    ]
    for lib in libs:
        pyi += ["--add-binary", f"{lib}{sep}{dest}"]
    contract = NATIVE / "contract.json"
    if contract.is_file():
        pyi += ["--add-data", f"{contract}{sep}{dest}"]
    # Drag-and-drop UI (`parakeet-batch ui`): it is imported lazily from cli.main, so name it
    # explicitly, and ship its front-end files where ui/server.py looks for them
    # (Path(__file__).parent / "static", i.e. <bundle>/parakeet_batch/ui/static).
    static = ROOT / "src" / "parakeet_batch" / "ui" / "static"
    if not (static / "index.html").is_file():
        sys.exit(f"UI front-end files missing in {static}")
    pyi += [
        "--collect-submodules", "parakeet_batch",
        "--hidden-import", "parakeet_batch.ui.server",
        "--add-data", f"{static}{sep}parakeet_batch/ui/static",
    ]
    if not args.no_ffmpeg:
        pyi += ["--add-binary", f"{stage_ffmpeg()}{sep}{dest}"]
    pyi.append(str(ROOT / "scripts" / "pyinstaller_entry.py"))
    run(pyi)

    out = ROOT / "dist" / (target_name() + (".exe" if IS_WIN else ""))
    print(f"\nBuilt {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
