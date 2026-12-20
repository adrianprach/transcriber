# AGENTS.md

Notes for coding agents working in this repository.

## Launching

`./setup.sh` / `.\setup.ps1` install the `parakeet-batch` command for the user (`uv tool install`),
so users just run `parakeet-batch`:

- `parakeet-batch` (no arguments) opens the drag-and-drop UI with model auto-discovery and the saved
  default. Without a terminal it prints a short usage and exits 2 instead of starting a server
  (the frozen single-file binary always opens the UI, so double-clicking it works).
- `parakeet-batch cli [OPTIONS]` is the guided terminal mode; `parakeet-batch INPUT...` transcribes
  directly; `ui`, `doctor`, `fetch-engine`, `download-model` are subcommands.
- From a source checkout without installing, prefix with `uv run` (e.g. `uv run parakeet-batch`).
- `PARAKEET_UI_NO_BROWSER=1` starts the UI without opening a browser (for smoke tests).

## ui-sdk (Svelte front end in `web/`)

The UI that `parakeet-batch` opens is a Svelte 5 app (runes, Vite, TypeScript) in `web/`, built with
[ui-sdk](https://ui-sdk.dev) (`@ui-sdk/svelte`, `@ui-sdk/core`). Paths below are relative to `web/`.

Before using ui-sdk, follow the ui-sdk skill if it's installed (`.claude/skills/ui-sdk/SKILL.md`),
and read `node_modules/@ui-sdk/svelte/docs/llms.txt`. To build a new component, also search
`node_modules/@ui-sdk/svelte/docs/core.md` by heading, and read `rendering.md` next to it.

After changing the front end, run `pnpm install && pnpm build` in `web/`: it type-checks with
svelte-check and writes the static files the Python server ships in
`src/parakeet_batch/ui/static/`. Commit that output so end users never need Node.
