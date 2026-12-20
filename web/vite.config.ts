import { defineConfig } from "vite";
import { svelte } from "@sveltejs/vite-plugin-svelte";

// `pnpm build` writes straight into the Python package, so `parakeet-batch ui` serves it with
// no Node at runtime. `pnpm dev` proxies /api to a running `parakeet-batch ui --port 8765`.
const apiPort = process.env.PARAKEET_UI_PORT ?? "8765";

export default defineConfig({
  plugins: [svelte()],
  base: "/",
  build: {
    outDir: "../src/parakeet_batch/ui/static",
    emptyOutDir: true,
    assetsDir: "assets",
    sourcemap: false,
  },
  server: {
    proxy: { "/api": { target: `http://127.0.0.1:${apiPort}`, changeOrigin: true } },
  },
});
