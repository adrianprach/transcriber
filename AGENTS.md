# AGENTS.md

Notes for coding agents working in this repository.

## ui-sdk (React front end in `web/`)

The UI for `parakeet-batch ui` is a React 19 app in `web/` built with [ui-sdk](https://ui-sdk.dev)
(`@ui-sdk/react`, `@ui-sdk/core`). Paths below are relative to `web/`.

Before using ui-sdk, follow the ui-sdk skill if it's installed, and read
`node_modules/@ui-sdk/react/docs/llms.txt`. To build a new component, also search
`node_modules/@ui-sdk/react/docs/core.md` by heading, and read `rendering.md` next to it.

After changing the front end, run `pnpm build` in `web/`: it writes the static files the Python
server ships in `src/parakeet_batch/ui/static/`. Commit that output so end users never need Node.
