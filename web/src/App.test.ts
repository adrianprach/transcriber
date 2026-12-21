import { render, screen, waitFor } from "@testing-library/svelte";
import { userEvent } from "@testing-library/user-event";
import { createAgent } from "@ui-sdk/svelte/agent";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App.svelte";

const LOCAL_MODEL = {
  path: "/models/parakeet-unified-en-0.6b-Q8_0.gguf",
  file: "parakeet-unified-en-0.6b-Q8_0.gguf",
  name: "Parakeet Unified EN 0.6B",
  architecture: "parakeet",
  size: "697 MB",
  size_bytes: 731357568,
  is_asr: true,
  is_default: true,
  exists: true,
  catalog_id: "parakeet-unified-en-0.6b-q8_0",
};

const CATALOG_MODELS = [
  {
    id: "parakeet-unified-en-0.6b-q8_0",
    name: "Parakeet Unified EN 0.6B (Q8_0)",
    architecture: "parakeet",
    languages: "English",
    description: "Best accuracy & speed for English.",
    filename: "parakeet-unified-en-0.6b-Q8_0.gguf",
    size_bytes: 731357568,
    size: "697 MB",
    recommended: true,
    local_path: LOCAL_MODEL.path,
    partial_bytes: 0,
  },
  {
    id: "parakeet-tdt-0.6b-v3-q8_0",
    name: "Parakeet TDT 0.6B v3 (Q8_0)",
    architecture: "parakeet",
    languages: "25 European languages",
    description: "Fast multilingual Parakeet.",
    filename: "parakeet-tdt-0.6b-v3-Q8_0.gguf",
    size_bytes: 739508576,
    size: "705 MB",
    recommended: false,
    local_path: null,
    partial_bytes: 0,
  },
];

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function createFetchMock() {
  let engineState = {
    model_path: LOCAL_MODEL.path,
    state: "loaded" as const,
    message: null,
    backend: "MTL0",
    load_s: 0.42,
  };
  let savedFormats = ["txt", "srt"];
  let outputDir = "/tmp/Transcripts";
  const downloads: Array<Record<string, unknown>> = [];
  const calls: Array<{ method: string; url: string; body?: unknown }> = [];

  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ method, url, body });

    if (method === "GET" && url === "/api/status") {
      return jsonResp({
        version: "0.1.0",
        platform: "darwin",
        host: "127.0.0.1",
        port: 8765,
        ffmpeg: { ok: true, path: "/opt/homebrew/bin/ffmpeg" },
        native: { ok: true, path: "/native/libtranscribe.dylib" },
        engine: engineState,
        models_dir: "/tmp/models",
        native_dialogs: true,
        media_exts: [".mp3", ".mp4", ".wav"],
        settings: { model_path: LOCAL_MODEL.path, output_dir: outputDir, formats: savedFormats },
        default_output_dir: outputDir,
      });
    }
    if (method === "GET" && url.startsWith("/api/models")) {
      return jsonResp({ models: [LOCAL_MODEL], default: LOCAL_MODEL.path });
    }
    if (method === "GET" && url === "/api/catalog") {
      return jsonResp({ models_dir: "/tmp/models", models: CATALOG_MODELS });
    }
    if (method === "GET" && url === "/api/downloads") {
      return jsonResp({ downloads });
    }
    if (method === "GET" && url === "/api/jobs") {
      return jsonResp({ jobs: [], busy: false });
    }
    if (method === "GET" && url.startsWith("/api/log")) {
      const parsed = new URL(url, "http://127.0.0.1");
      const after = Number(parsed.searchParams.get("after") ?? "0");
      const lines = [
        { seq: 1, t: 1700000000, level: "ok", text: "Loaded parakeet-unified-en-0.6b-Q8_0.gguf (MTL0)" },
      ].filter((line) => line.seq > after);
      return jsonResp({ lines, next: 1 });
    }
    if (method === "POST" && url === "/api/models/load") {
      return jsonResp({ engine: engineState, model: LOCAL_MODEL });
    }
    if (method === "POST" && url === "/api/models/select") {
      return jsonResp({ model: LOCAL_MODEL, warning: null });
    }
    if (method === "POST" && url === "/api/settings") {
      if (body?.formats) savedFormats = body.formats;
      if (body?.output_dir) outputDir = body.output_dir;
      return jsonResp({ settings: { model_path: LOCAL_MODEL.path, output_dir: outputDir, formats: savedFormats } });
    }
    if (method === "POST" && url === "/api/downloads") {
      const rec = {
        id: "d1",
        model_id: body?.id ?? "parakeet-tdt-0.6b-v3-q8_0",
        name: "Parakeet TDT 0.6B v3 (Q8_0)",
        state: "downloading",
        bytes_done: 1000,
        bytes_total: 4000,
        progress: 0.25,
        speed_bps: 1000,
        eta_s: 3,
        resumed_from: 0,
        path: null,
        message: null,
      };
      downloads.splice(0, downloads.length, rec);
      return jsonResp({ download: rec });
    }
    if (method === "POST" && url === "/api/dialog/files") {
      return jsonResp({ paths: ["/tmp/meeting.mp3"] });
    }
    if (method === "POST" && url === "/api/jobs") {
      return jsonResp({ job_ids: ["j1"] });
    }
    return jsonResp({ ok: true });
  });

  return { mock, calls };
}

const agent = createAgent();

describe("parakeet-batch Svelte UI", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute("data-theme");
    window.history.replaceState(null, "", "/?t=test-token");
  });

  it("exposes named controls to an agent and switches theme, formats, and model", async () => {
    const { mock, calls } = createFetchMock();
    vi.stubGlobal("fetch", mock);

    render(App);
    await screen.findByText("Loaded and ready");

    const components = agent
      .snapshot()
      .filter((entry) => !entry.offPage && entry.component !== "more" && entry.component !== "closed");

    for (const entry of components) {
      expect(entry.label, `${entry.component} ${entry.ref} has no name`).toBeTruthy();
    }

    const labels = components.map((entry) => entry.label);
    for (const expected of [
      "Open output folder",
      "Color theme",
      "Browse files…",
      "Speech model",
      "Use another .gguf file…",
      "Change…",
      "Output formats",
      "Start the queue",
    ]) {
      expect(labels, `${expected} missing from agent snapshot`).toContain(expected);
    }

    const actResult = await agent.act({
      steps: [
        { ref: "Color theme", action: "setValue", args: ["Paper"] },
        { ref: "Speech model", action: "setValue", args: ["Parakeet TDT 0.6B v3 (Q8_0) · 705 MB (not on disk)"] },
      ],
    });
    expect(actResult.ok, actResult.error?.message).toBe(true);
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
    expect(localStorage.getItem("parakeet-theme")).toBe("light");
    await screen.findByText("Not on disk");

    const downloadBtn = await screen.findByRole("button", { name: "Download and load" });
    await userEvent.click(downloadBtn);
    await screen.findByText("Downloading model…");
    expect(calls.some((c) => c.method === "POST" && c.url === "/api/downloads")).toBe(true);
    expect(screen.getByRole("button", { name: "Cancel model download" })).toBeTruthy();
  });

  it("keeps at least one output format checked and submits staged files", async () => {
    const { mock, calls } = createFetchMock();
    vi.stubGlobal("fetch", mock);

    render(App);
    await screen.findByText("Loaded and ready");

    const txtBox = screen.getByRole("checkbox", { name: ".txt" });
    const srtBox = screen.getByRole("checkbox", { name: ".srt" });
    await userEvent.click(txtBox);
    await waitFor(() => expect(txtBox.getAttribute("aria-checked")).toBe("false"));
    await userEvent.click(srtBox);
    expect(srtBox.getAttribute("aria-checked")).toBe("true");

    await userEvent.click(screen.getByRole("button", { name: "Browse files…" }));
    await screen.findByText("meeting.mp3");

    const startBtn = screen.getByRole("button", { name: "Start the queue" });
    await waitFor(() => expect(startBtn.getAttribute("aria-disabled")).toBeNull());
    await userEvent.click(startBtn);
    await waitFor(() => {
      expect(calls.some((c) => c.method === "POST" && c.url === "/api/jobs")).toBe(true);
    });
  });

  it("opens in Graphite when no theme is saved", async () => {
    vi.stubGlobal("fetch", createFetchMock().mock);

    render(App);
    await screen.findByText("Loaded and ready");

    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
    expect(screen.getByText("Graphite").closest('[data-slot="segmented-control-item"]')?.hasAttribute("data-checked")).toBe(true);
  });

  it.each([
    ["light", "light"],
    ["system", null],
  ])("keeps a saved %s theme", async (saved, attr) => {
    localStorage.setItem("parakeet-theme", saved);
    vi.stubGlobal("fetch", createFetchMock().mock);

    render(App);
    await screen.findByText("Loaded and ready");

    expect(document.documentElement.getAttribute("data-theme")).toBe(attr);
  });
});
