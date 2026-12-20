#!/usr/bin/env bash
# Interactive setup for parakeet-batch on macOS and Linux.
# Safe to re-run; asks before every install or download. Use --dry-run / --check to inspect only.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

ASSUME_YES=0
DRY_RUN=0
WITH_UI_DEV=0
NO_MODEL=0
SKIP_ENGINE=0
MODEL_ID="parakeet-unified-en-0.6b-q8_0"

usage() {
  cat <<'EOF'
Usage: ./setup.sh [options]

Checks for required tools and, after asking, sets up parakeet-batch.

Options:
  -y, --yes         Answer yes to install/download prompts
      --dry-run     Print what would be checked and run without changing anything
      --check       Alias for --dry-run
      --with-ui-dev Also check/install Node.js (20+) and pnpm for editing web/
      --no-model    Skip offering to download a default GGUF model
      --model ID    Catalog model ID to offer (default: parakeet-unified-en-0.6b-q8_0)
      --skip-engine Skip checking/fetching the prebuilt transcribe.cpp library
  -h, --help        Show this help and exit
EOF
}

while (( $# > 0 )); do
  case "$1" in
    -y|--yes) ASSUME_YES=1 ;;
    --dry-run|--check) DRY_RUN=1 ;;
    --with-ui-dev) WITH_UI_DEV=1 ;;
    --no-model) NO_MODEL=1 ;;
    --model)
      if (( $# < 2 )); then
        echo "Error: --model requires a model ID." >&2
        exit 2
      fi
      MODEL_ID="$2"
      shift
      ;;
    --skip-engine) SKIP_ENGINE=1 ;;
    -h|--help) usage; exit 0 ;;
    *)
      echo "Error: unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
  shift
done

have() { command -v "$1" >/dev/null 2>&1; }

confirm() {
  local prompt="$1"
  if (( ASSUME_YES )); then
    return 0
  fi
  if [[ ! -t 0 ]]; then
    echo "  (non-interactive shell; skipping. Pass --yes to approve automatically.)"
    return 1
  fi
  local reply=""
  read -r -p "  ${prompt} [y/N]: " reply || return 1
  case "$reply" in
    y|Y|yes|YES) return 0 ;;
    *) return 1 ;;
  esac
}

run_step() {
  local prompt="$1"
  shift
  if (( DRY_RUN )); then
    printf "  [dry-run] Would run:"
    printf " %q" "$@"
    printf "\n"
    return 0
  fi
  echo "  Will run: $*"
  if confirm "$prompt"; then
    "$@"
    return 0
  fi
  echo "  Skipped."
  return 1
}

OS_NAME="$(uname -s)"
echo "parakeet-batch setup (${OS_NAME})"
if (( DRY_RUN )); then
  echo "Mode: check/dry-run (no installs or file changes will be made)"
fi
echo ""

# 1. uv (Python toolchain)
if have uv; then
  echo "✓ uv: $(command -v uv) ($(uv --version 2>/dev/null || echo 'found'))"
else
  echo "✗ uv: not found"
  if [[ "$OS_NAME" == "Darwin" ]] && have brew; then
    run_step "Install uv via Homebrew?" brew install uv || true
  else
    if (( DRY_RUN )); then
      echo "  [dry-run] Would run: curl -LsSf https://astral.sh/uv/install.sh | sh"
    else
      echo "  Will run: curl -LsSf https://astral.sh/uv/install.sh | sh"
      if confirm "Install uv using the official Astral installer?"; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
      else
        echo "  Skipped. Install uv from https://docs.astral.sh/uv/ before running parakeet-batch."
      fi
    fi
  fi
fi

# 2. ffmpeg (audio/video decoder)
if have ffmpeg; then
  echo "✓ ffmpeg: $(command -v ffmpeg)"
else
  echo "✗ ffmpeg: not found"
  if [[ "$OS_NAME" == "Darwin" ]]; then
    if have brew; then
      run_step "Install ffmpeg via Homebrew?" brew install ffmpeg || true
    else
      echo "  Install Homebrew (https://brew.sh), then run: brew install ffmpeg"
    fi
  elif have apt-get; then
    run_step "Install ffmpeg via apt-get?" sudo apt-get install -y ffmpeg || true
  elif have dnf; then
    run_step "Install ffmpeg via dnf?" sudo dnf install -y ffmpeg || true
  elif have pacman; then
    run_step "Install ffmpeg via pacman?" sudo pacman -S --noconfirm ffmpeg || true
  elif have zypper; then
    run_step "Install ffmpeg via zypper?" sudo zypper install -y ffmpeg || true
  else
    echo "  Please install ffmpeg using your system package manager."
  fi
fi

# 3. Python project environment
echo ""
if have uv; then
  echo "Project environment:"
  run_step "Set up/refresh the project .venv with uv sync?" uv sync || true
else
  echo "Skipping uv sync until uv is installed."
fi

# 4. Prebuilt transcribe.cpp native library
echo ""
if (( SKIP_ENGINE )); then
  echo "Skipping native engine check (--skip-engine)."
else
  NATIVE_LIB=""
  if [[ "$OS_NAME" == "Darwin" ]]; then
    NATIVE_LIB="${ROOT_DIR}/src/parakeet_batch/_native/libtranscribe.dylib"
  else
    NATIVE_LIB="${ROOT_DIR}/src/parakeet_batch/_native/libtranscribe.so"
  fi
  if [[ -f "$NATIVE_LIB" ]]; then
    echo "✓ Native engine: ${NATIVE_LIB}"
  else
    echo "✗ Native engine: missing (${NATIVE_LIB})"
    echo "  Note: If no prebuilt archive exists for your CPU/OS, build from source with ./scripts/build_engine.sh"
    if have uv; then
      run_step "Download verified prebuilt transcribe.cpp engine?" uv run parakeet-batch fetch-engine || true
    else
      echo "  [dry-run] Would run: uv run parakeet-batch fetch-engine"
    fi
  fi
fi

# 5. The `parakeet-batch` command, usable from any folder.
# Installed after the engine step because uv tool copies src/parakeet_batch/_native/ at install time;
# reinstalling on every run keeps the command in sync with this checkout.
echo ""
NEW_SHELL_NOTE=""
if have uv; then
  echo "Command:"
  if have parakeet-batch; then
    echo "  Current: $(command -v parakeet-batch)"
  fi
  if run_step "Install/refresh the 'parakeet-batch' command for your user (runs from any folder)?" uv tool install --force --reinstall .; then
    if (( ! DRY_RUN )); then
      uv tool update-shell >/dev/null 2>&1 || true
      if have parakeet-batch; then
        echo "✓ parakeet-batch command: $(command -v parakeet-batch)"
      else
        NEW_SHELL_NOTE="$(uv tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"
        echo "✓ parakeet-batch installed in ${NEW_SHELL_NOTE} (open a new terminal so it is on your PATH)"
      fi
    fi
  fi
else
  echo "Skipping the parakeet-batch command until uv is installed."
fi

# 6. Optional Node.js + pnpm (only needed to edit/rebuild web/)
if (( WITH_UI_DEV )); then
  echo ""
  echo "Optional UI development tools (only needed to modify web/):"
  NODE_OK=0
  if have node; then
    NODE_VER="$(node --version 2>/dev/null || echo "")"
    NODE_MAJOR="${NODE_VER#v}"
    NODE_MAJOR="${NODE_MAJOR%%.*}"
    if [[ "$NODE_MAJOR" =~ ^[0-9]+$ ]] && (( NODE_MAJOR >= 20 )); then
      echo "✓ node: $(command -v node) (${NODE_VER})"
      NODE_OK=1
    else
      echo "✗ node: ${NODE_VER:-unknown} (Node 20+ recommended for web/)"
    fi
  else
    echo "✗ node: not found"
  fi

  if (( ! NODE_OK )); then
    if [[ "$OS_NAME" == "Darwin" ]] && have brew; then
      run_step "Install Node.js LTS via Homebrew?" brew install node || true
    else
      echo "  Install Node.js 20+ from https://nodejs.org or via your package manager."
    fi
  fi

  if have pnpm; then
    echo "✓ pnpm: $(command -v pnpm) ($(pnpm --version 2>/dev/null || echo 'found'))"
  else
    echo "✗ pnpm: not found"
    if have corepack; then
      run_step "Enable pnpm via corepack?" corepack enable pnpm || true
    else
      echo "  Install pnpm from https://pnpm.io/installation"
    fi
  fi

  if have pnpm || (( DRY_RUN )); then
    run_step "Install web/ front-end dependencies?" pnpm --dir "${ROOT_DIR}/web" install || true
  fi
fi

# 7. Default GGUF model
echo ""
if (( NO_MODEL )); then
  echo "Skipping default model check (--no-model)."
else
  CFG_PATH="${PARAKEET_BATCH_CONFIG:-$HOME/.config/parakeet-batch/config.json}"
  HAS_MODEL=0
  MODEL_DETAIL=""

  if [[ -f "$CFG_PATH" ]] && have python3; then
    MODEL_DETAIL="$(python3 - "$CFG_PATH" <<'PYEOF'
import json, pathlib, sys
cfg = pathlib.Path(sys.argv[1])
try:
    data = json.loads(cfg.read_text(encoding="utf-8"))
    raw = data.get("model_path", "") if isinstance(data, dict) else ""
    if isinstance(raw, str) and raw.strip():
        p = pathlib.Path(raw).expanduser()
        if p.is_file():
            print(str(p))
except Exception:
    pass
PYEOF
)"
    if [[ -n "$MODEL_DETAIL" ]]; then
      HAS_MODEL=1
    fi
  fi

  if (( HAS_MODEL )); then
    echo "✓ Default model: ${MODEL_DETAIL}"
  else
    echo "✗ Default model: not configured (or missing on disk)"
    echo "  Default download: ${MODEL_ID} (~697 MB, English recommended)"
    if have uv; then
      run_step "Download ${MODEL_ID} and set it as default?" uv run parakeet-batch download-model "$MODEL_ID" --set-default || true
    else
      echo "  [dry-run] Would run: uv run parakeet-batch download-model ${MODEL_ID} --set-default"
    fi
  fi
fi

cat <<'EOF'

How to launch (from any folder):
  parakeet-batch                # drag-and-drop UI (opens in your browser; Ctrl+C stops it)
  parakeet-batch cli            # guided interactive mode in the terminal
  parakeet-batch FILE...        # transcribe files directly
  parakeet-batch doctor         # verify environment readiness
EOF
if [[ -n "$NEW_SHELL_NOTE" ]]; then
  echo "  (Open a new terminal first so ${NEW_SHELL_NOTE} is on your PATH.)"
fi
cat <<'EOF'

Running from source without installing: uv run parakeet-batch (in this folder).
End users do not need Node.js — the built Svelte UI ships inside the Python package.
To edit the UI in web/, run: ./setup.sh --with-ui-dev
EOF
