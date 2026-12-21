# parakeet-batch

Fast offline batch transcription CLI for audio and video recordings, powered by [`transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) and GGUF ASR models (such as NVIDIA Parakeet, Whisper, SenseVoice, and others supported by `transcribe.cpp`).

![parakeet-batch UI: the default model is loaded, an mp3 and an mp4 are added, queued, transcribed, and saved as .txt and .srt](docs/demo.gif)

Run `parakeet-batch` (after `./setup.sh`) to open this window. It finds your models automatically.

## Features

- **Offline-first at runtime** — zero third-party Python runtime dependencies (pure Python stdlib + `ctypes` bindings to `libtranscribe`); optional one-click GGUF downloads and verified prebuilt engine fetches only touch the network when you ask.
- **Any audio or video input** — decodes containers via `ffmpeg` to 16 kHz mono float32 PCM while detecting silence intervals in a single pass.
- **Fast long-audio chunking & overlap merging** — splits long recordings at quiet pauses (falling back to lowest-energy windows in continuous speech), runs batched GPU/Metal inference (`batch_size=4`, ~30s chunks), and aligns overlapping words via Smith-Waterman DP without dropped or duplicated words.
- **Automatic GGUF discovery & saved choice** — without `--model`, scans `mdfind` (macOS), Hex/Handy model folders, `~/.cache/huggingface`, `~/.local/share/models`, `~/models`, and `./models`, filters out non-ASR GGUFs (e.g. `silero-vad`), prompts interactively, and saves your selection in `~/.config/parakeet-batch/config.json`.
- **Flexible output formats** — writes `.txt` and `.srt` next to the input by default (or to `-o OUTDIR`), with optional `.json` containing cues, word timestamps, and timing metrics.
- **Drag-and-drop window** — just run `parakeet-batch`: it opens a Svelte 5 + `@ui-sdk/svelte` local app served by the stdlib HTTP server: drop files, inspect/download models with a green loaded indicator, watch the terminal activity log, and save transcripts to your output folder.

## Setup (macOS, Linux, Windows)

Run the setup script from the repository root. It checks what is already installed, prints every command before running it, asks for confirmation first, and is safe to re-run:

```bash
# macOS / Linux
./setup.sh                # interactive check & install (asks before each step)
./setup.sh --yes          # auto-approve prompts
./setup.sh --dry-run      # check only; installs or modifies nothing (--check is an alias)
./setup.sh --with-ui-dev  # also check/install Node.js 20+ and pnpm for editing web/
```

```powershell
# Windows (PowerShell 5.1+ / 7+)
.\setup.ps1               # interactive check & install (asks before each step)
.\setup.ps1 -Yes          # auto-approve prompts
.\setup.ps1 -DryRun       # check only; installs or modifies nothing (-Check is an alias)
.\setup.ps1 -WithUiDev    # also check/install Node.js 20+ and pnpm for editing web/
```

(`install.sh` is kept as a thin wrapper around `./setup.sh`.)

The setup script installs (or refreshes) the `parakeet-batch` command for your user with `uv tool install`, so afterwards it runs from any folder:

```bash
parakeet-batch            # opens the drag-and-drop UI in your browser
```

If the shell says the command is not found right after setup, open a new terminal (uv adds `~/.local/bin` to your PATH). To run from a source checkout without installing, prefix any command with `uv run`, e.g. `uv run parakeet-batch`.

You can also run the checks and fetchers directly:

```bash
parakeet-batch doctor                  # check Python, engine, ffmpeg, model, optional Node
parakeet-batch fetch-engine            # download verified prebuilt transcribe.cpp 0.6.0 libs
parakeet-batch download-model --list   # list curated GGUF models with sizes
parakeet-batch download-model --set-default
```

## Dependencies

| Who | Needed | Not needed anymore |
| --- | --- | --- |
| **End user (from clone)** | `uv` (manages Python ≥ 3.9), `ffmpeg`, prebuilt `libtranscribe` (fetched via `parakeet-batch fetch-engine` / `setup.*`), one GGUF model | `cmake`, C++ compiler, `git` submodule build, Node.js, `pnpm`, third-party Python runtime deps |
| **End user (single-file binary)** | One GGUF model only | Everything else (Python, engine, ffmpeg, and UI are bundled) |
| **CI / binary builds** | `uv`, PyInstaller, `imageio-ffmpeg` (optional with `--no-ffmpeg`) | MSVC / C++ toolchain (unless `--build-engine` is passed), Node.js |
| **UI developer (editing `web/`)** | Node.js 20+, `pnpm` (`cd web && pnpm install && pnpm build`) | — |

**Trade-off (committed static UI):** `web/` is a Svelte 5 + Vite + TypeScript app using `@ui-sdk/svelte`, `@ui-sdk/core`, and self-hosted variable fonts (Inter, JetBrains Mono). Running `pnpm build` writes the production static files into `src/parakeet_batch/ui/static/`, which is committed to git. That slightly grows the repository (~540 KB for HTML/JS/CSS/woff2), but end users, CI, and PyInstaller builds never need Node.js or network access to run the UI.

## Desktop-style UI (drag & drop)

```bash
parakeet-batch                       # opens the window in your default browser
parakeet-batch ui --port 8765        # fixed port instead of a free one
parakeet-batch ui --no-browser       # just print the link (open it yourself)
uv run parakeet-batch                # from a source checkout, without installing
```

The UI finds local models automatically and remembers your default. The terminal prints `parakeet-batch UI running at http://127.0.0.1:PORT/?t=…`. Press Ctrl+C there to stop it (closing the tab does not stop the server). When `parakeet-batch` runs with no arguments outside a terminal (from a script or pipe), it prints a short usage and exits with status 2 instead of starting a server; use `parakeet-batch ui` there if you really want one. The single-file download opens the same window when run with no arguments, including when it is double-clicked.

What you get:

- **Add files:** drop audio or video files (mp3, wav, m4a, flac, ogg, opus, mp4, mov, mkv, webm, …) on the dashed drop zone, or click **Browse files…**. Several files form a queue transcribed one after another with the model loaded once.
- **01 Model:** lists local ASR models discovered on this machine plus a small curated list of supported GGUF models available to download (`Parakeet Unified EN 0.6B Q8_0/Q4_K_M`, `Parakeet TDT 0.6B v3`, `Whisper Large v3 Turbo`, `SenseVoice Small`). Shows a green **Loaded and ready** box once loaded, or a **Not on disk** card with **Download and load** (resumable `.part` downloads saved to `~/.local/share/models/parakeet-batch`, or `$PARAKEET_MODELS_DIR`, which discovery already scans). **Use another .gguf file…** points at any custom `.gguf` file.
- **02 Output:** `~/Transcripts` by default (created when first needed), changeable with **Change…**, plus `.txt` / `.srt` / `.json` checkboxes (at least one always stays selected). Last-used folder and formats are saved in `~/.config/parakeet-batch/config.json` (`ui_output_dir`, `ui_formats`).
- **Queue & activity log:** thin per-file progress bars, plain error messages, queued-job cancel and **Clear finished**, **Open output folder**, and a dark terminal log panel with a blinking cursor (respects `prefers-reduced-motion`).
- **Themes & accessibility:** **Graphite** (dark, the default: `#1B1A19`, `#EDEBE6` ink, `#8AB4F8` blue accent), **Paper** (light: `#F6F4EF` paper, `#1F1E1C` ink, `#2456C9` blue accent) and **Auto** (follows the OS). Your choice is remembered in the browser. Inter for text, JetBrains Mono for paths, labels and the log; numbered `01 / MODEL` section labels, thin rules and a dot-grid divider. Green is reserved for **Loaded and ready** and **done**. Text meets WCAG AA (≥ 4.5:1) in both themes, with keyboard navigation via `@ui-sdk/svelte` and full accessible labels.

| Paper | Graphite |
| --- | --- |
| ![Paper theme after transcribing two files](docs/screenshot-paper.png) | ![Graphite theme after transcribing two files](docs/screenshot-graphite.png) |
- **Video** is handled like in the CLI: ffmpeg extracts the audio track. If ffmpeg is missing, the header pill and banner show the install command.

**Privacy and security:** the server listens on 127.0.0.1 only and needs a random token created at each launch (it is in the printed link). Requests with any other host name are refused. Fonts and UI assets are bundled locally—nothing calls external servers unless you click **Download and load**.

**Why a local web UI?** It keeps the Python runtime stdlib-only: no Tk, Qt or Electron. Tk's drag and drop needs `tkdnd` and Tk is missing from many Python builds; Qt or Electron would add 100+ MB. The trade-offs:

- Browsers don't reveal where a dropped file lives, so **dropped files are uploaded**: copied over localhost into a temporary folder, transcribed, then deleted. **Browse files…** instead opens a native picker (AppleScript on macOS, `zenity` or `kdialog` on Linux) that passes real paths, so nothing is copied. Without a native picker, Browse falls back to the browser's file chooser.
- It opens as a browser tab, not a window of its own.

## Single-file download (no install)

Each platform gets one self-contained executable. Python, the transcription engine and ffmpeg are all inside it.

| Platform | File | Accelerated by |
| --- | --- | --- |
| macOS (Apple Silicon) | `parakeet-batch-macos-arm64` | Metal GPU |
| Linux x86_64 / arm64 | `parakeet-batch-linux-x86_64` / `-linux-arm64` | CPU |
| Windows x86_64 | `parakeet-batch-windows-x86_64.exe` | CPU |

```bash
chmod +x parakeet-batch-macos-arm64           # macOS/Linux, once
xattr -d com.apple.quarantine parakeet-batch-macos-arm64   # macOS: if Gatekeeper blocks the download
./parakeet-batch-macos-arm64                  # drag-and-drop window (also when double-clicked)
./parakeet-batch-macos-arm64 cli              # guided mode
./parakeet-batch-macos-arm64 meeting.mp4      # direct mode
```

You still need a model `.gguf` (see [Getting a model](#getting-a-model)). It's 0.6–1 GB, so it is not bundled.

### Building the executables

PyInstaller can't cross-compile, so each file is built on its own OS:

- **All platforms:** push a tag such as `v0.2.0`, or run the "Build binaries" workflow from the GitHub Actions tab ([.github/workflows/build.yml](.github/workflows/build.yml)). The files are attached to the release.
- **Locally, for the current OS:**
  ```bash
  uv run --with pyinstaller --with imageio-ffmpeg python scripts/build_binary.py   # -> dist/
  ```
  By default this fetches verified prebuilt `transcribe.cpp` libraries (no C++ compiler required). Pass `--build-engine` to compile from source, `--skip-engine` to reuse `src/parakeet_batch/_native/`, or `--no-ffmpeg` to rely on the system ffmpeg. If compiling from source runs out of memory, set `JOBS=2`.

The bundled ffmpeg comes from [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) static builds, which are GPL-licensed. If you redistribute the executables publicly, follow ffmpeg's license terms, or build with `--no-ffmpeg`.

## Quick Start

```bash
git clone <this repo> parakeet-batch && cd parakeet-batch
./setup.sh                # macOS/Linux (or .\setup.ps1 on Windows); installs the command
parakeet-batch            # drag-and-drop window, from any folder
```

### Getting a model

Download any `transcribe.cpp`-compatible ASR GGUF from [`handy-computer`](https://huggingface.co/handy-computer), e.g. [`parakeet-unified-en-0.6b-gguf`](https://huggingface.co/handy-computer/parakeet-unified-en-0.6b-gguf) (English) or [`parakeet-tdt-0.6b-v3-gguf`](https://huggingface.co/handy-computer) (multilingual). Put it anywhere. The UI and guided mode find models in common folders (`~/models`, `~/.local/share/models`, `~/.cache/huggingface`, `./models`, Hex/Handy app folders, and Spotlight on macOS), or you can type or drag the `.gguf` path in.

## Guided (interactive) mode

Run `parakeet-batch cli` (or `parakeet-batch -i`). `cli` accepts all the options below; with INPUT files it transcribes them directly, like plain `parakeet-batch INPUT...`.

```
parakeet-batch — offline transcription (Ctrl+C to quit)

Model: ~/models/parakeet-unified-en-0.6b-Q8_0.gguf
Use this model? [Y/n]:
Drag files or a folder here (or type a path), then press Enter: ~/Desktop/Recordings
  + ~/Desktop/Recordings/standup.m4a
  + ~/Desktop/Recordings/all-hands.mp4
Output folder (Enter = next to each input file):
Formats txt,srt,json (Enter = txt,srt):
...
Transcribe more files? [y/N]:
```

- **Model:** keeps the saved default, or lists the models it finds. Pick a number or type/drag a `.gguf` path. The choice is saved in `~/.config/parakeet-batch/config.json` (override the location with `PARAKEET_BATCH_CONFIG`).
- **Inputs:** drag one or more files, or a folder (all audio/video files directly inside it), into the terminal. Tab completes paths.

## Direct mode

```bash
parakeet-batch meeting.mp4                           # writes meeting.txt + meeting.srt next to it
parakeet-batch a.m4a b.mp4 ~/Recordings/             # several files / folders, model loaded once
parakeet-batch -m ~/models/model.gguf rec.wav -o ./transcripts --format txt,srt,json
parakeet-batch --set-model ~/models/model.gguf       # save the default model without prompting
parakeet-batch --choose-model rec.wav                # re-pick the default model from a list
parakeet-batch ui [--port N] [--no-browser]          # start the drag-and-drop window with options
```

Without `--model`, the saved default is used. If there is none, you are asked to pick one (a terminal is needed).

### CLI Options

| Option | Default | Description |
| --- | --- | --- |
| (no arguments) | | Start the drag-and-drop window (needs a terminal; otherwise prints usage and exits 2) |
| `cli [OPTIONS]` | | Guided terminal mode (must be the first argument) |
| `ui [--port N] [--no-browser]` | | Start the drag-and-drop window (must be the first argument) |
| `doctor [--json]` | | Check Python, native engine, ffmpeg, default model, and optional Node/pnpm |
| `fetch-engine [--force] [--dry-run] [--from-file TGZ]` | | Download and verify prebuilt `transcribe.cpp` native libraries |
| `download-model [ID] [--list] [--set-default] [--dir DIR]` | `parakeet-unified-en-0.6b-q8_0` | Download a curated GGUF model (resumes `.part` files) |
| `INPUT...` | none: guided mode when other options are given | Audio/video files or folders |
| `-i, --interactive` | `false` | Start guided mode |
| `-m, --model PATH` | saved default | ASR GGUF model for this run |
| `--set-model PATH` | | Save the default model and exit |
| `--choose-model` | `false` | Re-discover models, prompt, save the default |
| `-o, --output-dir DIR` | next to each input | Where `.txt`, `.srt`, `.json` go |
| `--format LIST` | `txt,srt` | Comma-separated from `txt`, `srt`, `json` |
| `--backend` | `auto` | `auto`, `metal`, `vulkan`, `cuda`, `rocm`, or `cpu` |
| `--chunk-sec` | `30` | Target chunk duration in seconds |
| `--overlap-sec` | `2` | Overlap between adjacent chunks in seconds |
| `--batch-size` | `4` | Max chunks per batched inference call |
| `--threads` | `0` (`auto`) | CPU threads for decoding / CPU backend |
| `--library PATH` | bundled `_native/` | Explicit path to `libtranscribe` |
| `-q, --quiet` | `false` | Suppress progress and summary |
| `-v, --verbose` | `false` | Print `transcribe.cpp` backend diagnostics |

### Manual build (instead of `setup.sh`)

```bash
./scripts/build_engine.sh           # clone + build transcribe.cpp from source into src/parakeet_batch/_native/
uv tool install --force --reinstall .   # or: pipx install .
```

### Editing the Svelte UI (`web/`)

```bash
cd web
pnpm install
pnpm dev       # hot reload, proxies /api to `parakeet-batch ui --port 8765`
pnpm check     # svelte-check type check
pnpm test      # Vitest + ui-sdk agent-readiness tests
pnpm build     # writes production static files into src/parakeet_batch/ui/static/
```

## Measured Performance (Apple M3 Pro, Metal, `parakeet-unified-en-0.6b-Q8_0.gguf`)

Measured on Apple M3 Pro (`MTL0`) using `chunk_sec=30`, `overlap_sec=2`, `batch_size=4`:

- **Short MP4 clip (`18.75s`):** `0.60s` total (`RTF=0.0317`, `31.5x` real-time; `0.37s` / `50.9x` warm).
- **Long M4A recording (`32m 30.91s` / `1950.91s`):** `21.61s` total (`RTF=0.0111`, `90.3x` real-time).

Chunked batched inference (`30s`, `batch_size=4`) avoids quadratic `O(T^2)` full-attention slowdown and context drift on multi-minute clips, and runs ~5x faster than `transcribe.cpp` buffered streaming (`13.0x` on a 5-minute clip).

## Development & Tests

```bash
uv run pytest -v
```

Set `PARAKEET_UI_NO_BROWSER=1` to start the UI (including bare `parakeet-batch`) without opening a browser, e.g. for smoke tests.

Set `PARAKEET_TEST_MODEL=/path/to/model.gguf` to point the integration smoke test at a specific local model (otherwise it uses the saved config or first discovered ASR GGUF, skipping cleanly if none is present).

## Limitations

- `parakeet-unified-en-0.6b` is English-only (`en`); for other languages, pass a multilingual `transcribe.cpp` GGUF (such as `parakeet-tdt-0.6b-v3` or `whisper-*`).
- FFmpeg decodes the full audio track to a temporary uncompressed 16 kHz float32 PCM file (`~3.7 MB/min`, e.g. ~220 MB for a 1-hour recording) and cleans it up on exit.
- Speaker diarization is not included.
- Transcripts are named after the input file, so two inputs with the same name (e.g. `a/talk.mp3` and `b/talk.mp3`) sent to the same output folder overwrite each other's transcript.
- On the first Metal run after a reboot or shader cache reset, macOS compiles Metal pipelines (~5–6s one-time startup overhead).

## Changelog

Commits on `main` since the baseline (`9262ef5`), newest first.

**Graphite by default**

- *(this commit)* web, ui: open in the Graphite (dark) theme by default

**Paper / Graphite restyle**

- `1e10821` docs: add the Paper/Graphite restyle to the README changelog
- `8eeebf1` web, ui: restyle to Paper/Graphite themes with a blue accent and Inter

**Repository cleanup and merge**

- `8030a91` repo: stop tracking `.claude/` and `AGENTS.md`, refresh changelog hashes
- `4931ac2` Merge pull request #1 from adrianprach/feature/ui
- `3ec51c8` gitignore: ignore secrets, GGUF models, and local recordings/transcripts in the repo root

**One-command launch and demo**

- `4ea9637` docs: add UI demo GIF and a feature/ui changelog to the README
- `f87f65f` cli: open the UI on bare `parakeet-batch`, move guided mode to `parakeet-batch cli`

**Prebuilt engine, model catalog, setup scripts and Svelte UI**

- `9672269` web, ui: polish model path wrapping and clean CSS comments
- `90f4bd4` docs: document simplified dependencies, setup scripts, model downloads, and Svelte UI
- `2a48946` web, ui: implement Svelte 5 + ui-sdk editorial/terminal UI and build static assets
- `8cc3a0c` setup: add interactive cross-platform `setup.sh` and `setup.ps1`
- `04b899f` models, ui: add curated GGUF catalog, resumable downloads, model load state, and log API
- `b9ff4b3` engine, deps: add prebuilt `fetch-engine`, `doctor` check, and simplify packaging

**transcribe.cpp 0.6.0 and front-end framework**

- `938048c` web: set up Svelte 5 + Vite + TypeScript front end with ui-sdk
- `dabd36c` web: remove the React front-end scaffold (owner asked for Svelte instead)
- `3b3c8b2` web: set up React 19 + Vite + TypeScript front end with ui-sdk
- `84f8e20` engine: support transcribe.cpp 0.6.0 prebuilt libraries

**Drag-and-drop UI**

- `4000dd2` ui: stop cleanly on repeated Ctrl+C / SIGTERM
- `8b68a4b` docs: document the drag-and-drop UI and why it is a local web UI
- `7861382` packaging: bundle UI in the single-file binary, open it on double-click
- `4126dd4` tests: cover UI server, job queue, dialogs and `ui` CLI dispatch
- `c917a8a` ui: add drag-and-drop front end (vanilla HTML/CSS/JS, no build step)
- `becb4bb` ui: add local web UI backend (stdlib HTTP server, job queue, native pickers)
- `3869876` cli: expose `transcribe_one` with a progress hook and `output_paths_for`
