#!/usr/bin/env bash
# One-step setup: install prerequisites, build transcribe.cpp, install the `parakeet-batch` command.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

need() { command -v "$1" >/dev/null 2>&1; }

if [[ "$(uname -s)" == "Darwin" ]]; then
  if ! need brew; then
    echo "Homebrew is required: https://brew.sh" >&2
    exit 1
  fi
  for pkg in cmake ffmpeg uv; do
    need "$pkg" || brew install "$pkg"
  done
else
  missing=()
  for tool in cmake ffmpeg c++ git; do need "$tool" || missing+=("$tool"); done
  if (( ${#missing[@]} )); then
    echo "Please install: ${missing[*]} (e.g. sudo apt install cmake ffmpeg build-essential git)" >&2
    exit 1
  fi
  need uv || curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

./scripts/build_engine.sh
uv tool install --force --reinstall .
uv tool update-shell >/dev/null 2>&1 || true

cat <<'MSG'

Installed. Open a new terminal and run:

  parakeet-batch ui         # drag-and-drop window: drop files, pick a model, transcribe
  parakeet-batch            # guided mode in the terminal
  parakeet-batch FILE...    # direct mode

No model yet? Download a .gguf from https://huggingface.co/handy-computer
(e.g. parakeet-unified-en-0.6b-gguf) and choose it on first run
(in the window: Model -> "Choose another .gguf file...").
MSG
