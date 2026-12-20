# parakeet-batch

Fast offline batch transcription CLI for audio and video recordings, powered by [`transcribe.cpp`](https://github.com/handy-computer/transcribe.cpp) and GGUF ASR models (such as NVIDIA Parakeet, Whisper, SenseVoice, and others supported by `transcribe.cpp`).

## Features

- **100% offline at runtime** — zero network calls and zero third-party Python runtime dependencies (pure Python stdlib + `ctypes` bindings to `libtranscribe`).
- **Any audio or video input** — decodes containers via `ffmpeg` to 16 kHz mono float32 PCM while detecting silence intervals in a single pass.
- **Fast long-audio chunking & overlap merging** — splits long recordings at quiet pauses (falling back to lowest-energy windows in continuous speech), runs batched GPU/Metal inference (`batch_size=4`, ~30s chunks), and aligns overlapping words via Smith-Waterman DP without dropped or duplicated words.
- **Automatic GGUF discovery & saved choice** — without `--model`, scans `mdfind` (macOS), Hex/Handy model folders, `~/.cache/huggingface`, `~/.local/share/models`, `~/models`, and `./models`, filters out non-ASR GGUFs (e.g. `silero-vad`), prompts interactively, and saves your selection in `~/.config/parakeet-batch/config.json`.
- **Flexible output formats** — writes `.txt` and `.srt` next to the input by default (or to `-o OUTDIR`), with optional `.json` containing cues, word timestamps, and timing metrics.
- **Drag-and-drop window** — `parakeet-batch ui` opens a small local app in your browser: drop files, pick a model, get transcripts in a folder. Still offline, still no dependencies.

## Desktop-style UI (drag & drop)

```bash
parakeet-batch ui                    # opens the window in your default browser
parakeet-batch-ui                    # same thing, as its own command
uv run parakeet-batch ui             # from a source checkout, without installing
parakeet-batch ui --port 8765        # fixed port instead of a free one
parakeet-batch ui --no-browser       # just print the link (open it yourself)
```

The terminal prints `parakeet-batch UI running at http://127.0.0.1:PORT/?t=…`. Press Ctrl+C there to stop it (closing the tab does not stop the server). The single-file download starts the same window with `./parakeet-batch-macos-arm64 ui`, or on its own when launched without a terminal (for example double-clicked in a Linux file manager).

What you get:

- **Add files:** drop audio or video files (mp3, wav, m4a, flac, ogg, mp4, mov, mkv, webm, …) on the window, or click **Browse…**. Several files form a queue that is transcribed one after another, with the model loaded once.
- **Model:** a picker listing the ASR models found on this machine (same search as the CLI), with your saved default first. **Choose another .gguf file…** points at any other model; the choice becomes the saved default in `config.json`.
- **Output folder:** `~/Transcripts` by default (created when first needed), changeable with a folder picker. Transcripts use the CLI's naming, `<input name>.txt` / `.srt` / `.json`.
- **Formats:** TXT / SRT / JSON chips, TXT + SRT by default. The last-used folder and formats are remembered in `~/.config/parakeet-batch/config.json` (`ui_output_dir`, `ui_formats`).
- **Progress:** per-file status and progress bar, errors in plain words, queued files can be cancelled, and **Open output folder** shows the results in Finder or your file manager.
- **Video** is handled like in the CLI: ffmpeg extracts the audio track. If ffmpeg is missing, the window says so and shows the install command (`brew install ffmpeg`, `sudo apt install ffmpeg`, or `sudo dnf install ffmpeg`).

**Privacy and security:** the server listens on 127.0.0.1 only and needs a random token created at each launch (it is in the printed link). Requests with any other host name are refused. Nothing leaves your machine.

**Why a local web UI?** It keeps the project stdlib-only: no Tk, Qt or Electron. Tk's drag and drop needs the third-party `tkdnd` extension, and Tk itself is missing from many Python builds (for example Homebrew's `python` without `python-tk`). Qt or Electron would add 100+ MB. Browser drag and drop works the same on macOS and Linux. The trade-offs:

- Browsers don't reveal where a dropped file lives, so **dropped files are uploaded**: copied over localhost into a temporary folder, transcribed, then deleted. Their transcripts go to the chosen output folder. **Browse…** instead opens a native picker (AppleScript on macOS, `zenity` or `kdialog` on Linux) that passes real paths, so nothing is copied. Without a native picker, Browse falls back to the browser's file chooser, which uploads.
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
./parakeet-batch-macos-arm64 ui               # drag-and-drop window
./parakeet-batch-macos-arm64                  # guided mode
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
  Add `--no-ffmpeg` to rely on the system ffmpeg instead. If the C++ compile runs out of memory, set `JOBS=2`.

The bundled ffmpeg comes from [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg) static builds, which are GPL-licensed. If you redistribute the executables publicly, follow ffmpeg's license terms, or build with `--no-ffmpeg`.

## Quick Start

```bash
git clone <this repo> parakeet-batch && cd parakeet-batch
./install.sh          # installs cmake/ffmpeg/uv if missing, builds transcribe.cpp, installs the command
parakeet-batch ui     # drag-and-drop window (or: parakeet-batch for guided mode)
```

On Linux, install `cmake`, `ffmpeg`, a C++17 compiler and `git` first (`install.sh` tells you what's missing).

### Getting a model

Download any `transcribe.cpp`-compatible ASR GGUF from [`handy-computer`](https://huggingface.co/handy-computer), e.g. [`parakeet-unified-en-0.6b-gguf`](https://huggingface.co/handy-computer/parakeet-unified-en-0.6b-gguf) (English) or [`parakeet-tdt-0.6b-v3-gguf`](https://huggingface.co/handy-computer) (multilingual). Put it anywhere. The guided mode finds models in common folders (`~/models`, `~/.local/share/models`, `~/.cache/huggingface`, `./models`, Hex/Handy app folders, and Spotlight on macOS), or you can type or drag the `.gguf` path in.

## Guided (interactive) mode

Run `parakeet-batch` with no arguments (or `parakeet-batch -i`):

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
parakeet-batch ui [--port N] [--no-browser]          # start the drag-and-drop window instead
```

Without `--model`, the saved default is used. If there is none, you are asked to pick one (a terminal is needed).

### CLI Options

| Option | Default | Description |
| --- | --- | --- |
| `ui [--port N] [--no-browser]` | | Start the drag-and-drop window (must be the first argument) |
| `INPUT...` | none, which starts guided mode (the single-file binary opens the UI instead when there is no terminal) | Audio/video files or folders |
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

### Manual build (instead of `install.sh`)

```bash
./scripts/build_engine.sh           # clone + build transcribe.cpp, stage libs into src/parakeet_batch/_native/
uv tool install --force --reinstall .   # or: pipx install .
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

Set `PARAKEET_TEST_MODEL=/path/to/model.gguf` to point the integration smoke test at a specific local model (otherwise it uses the saved config or first discovered ASR GGUF, skipping cleanly if none is present).

## Limitations

- `parakeet-unified-en-0.6b` is English-only (`en`); for other languages, pass a multilingual `transcribe.cpp` GGUF (such as `parakeet-tdt-0.6b-v3` or `whisper-*`).
- FFmpeg decodes the full audio track to a temporary uncompressed 16 kHz float32 PCM file (`~3.7 MB/min`, e.g. ~220 MB for a 1-hour recording) and cleans it up on exit.
- Speaker diarization is not included.
- Transcripts are named after the input file, so two inputs with the same name (e.g. `a/talk.mp3` and `b/talk.mp3`) sent to the same output folder overwrite each other's transcript.
- On the first Metal run after a reboot or shader cache reset, macOS compiles Metal pipelines (~5–6s one-time startup overhead).
