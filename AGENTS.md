# AGENTS.md

Notes for coding agents working in this repository.

## ui-sdk (Svelte front end in `web/`)

The UI for `parakeet-batch ui` is a Svelte 5 app (runes, Vite, TypeScript) in `web/`, built with
[ui-sdk](https://ui-sdk.dev) (`@ui-sdk/svelte`, `@ui-sdk/core`). Paths below are relative to `web/`.

Before using ui-sdk, follow the ui-sdk skill if it's installed (`.claude/skills/ui-sdk/SKILL.md`),
and read `node_modules/@ui-sdk/svelte/docs/llms.txt`. To build a new component, also search
`node_modules/@ui-sdk/svelte/docs/core.md` by heading, and read `rendering.md` next to it.

After changing the front end, run `pnpm install && pnpm build` in `web/`: it type-checks with
svelte-check and writes the static files the Python server ships in
`src/parakeet_batch/ui/static/`. Commit that output so end users never need Node.
