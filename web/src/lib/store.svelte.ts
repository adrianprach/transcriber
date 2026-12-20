import { getContext, setContext } from "svelte";
import type { ListData } from "@ui-sdk/svelte/select";
import { ApiClient, ApiError, EXPIRED_MSG, initToken } from "./api";
import { baseName, extOf } from "./format";
import type {
  CatalogEntry,
  DownloadRecord,
  EngineStatus,
  JobRecord,
  LogLine,
  ModelEntry,
  OutputFormat,
  StagedEntry,
  StatusResponse,
} from "./types";

export type ThemeChoice = "system" | "light" | "dark";
export type ModelViewState =
  | "loaded"
  | "loading"
  | "on-disk"
  | "not-on-disk"
  | "downloading"
  | "verifying"
  | "load-error";

export interface ModelSelectItem {
  value: string;
  label: string;
}

const THEME_KEY = "parakeet-theme";
const STORE_KEY = Symbol("parakeet-app-store");
const TERMINAL_JOB_STATES = new Set(["done", "error", "cancelled"]);
const TERMINAL_DL_STATES = new Set(["done", "error", "cancelled"]);

function loadStoredTheme(): ThemeChoice {
  try {
    const raw = localStorage.getItem(THEME_KEY);
    if (raw === "light" || raw === "dark" || raw === "system") return raw;
  } catch {
    // Storage unavailable.
  }
  return "system";
}

function applyThemeAttr(theme: ThemeChoice): void {
  if (typeof document === "undefined") return;
  if (theme === "system") {
    document.documentElement.removeAttribute("data-theme");
  } else {
    document.documentElement.setAttribute("data-theme", theme);
  }
}

export class AppStore {
  readonly api: ApiClient;
  readonly notify: (kind: "error" | "warn" | "info" | "success", title: string, description?: string) => void;

  status = $state<StatusResponse | null>(null);
  models = $state<ModelEntry[]>([]);
  catalog = $state<CatalogEntry[]>([]);
  catalogModelsDir = $state<string>("");
  downloads = $state<DownloadRecord[]>([]);
  jobs = $state<JobRecord[]>([]);
  staged = $state<StagedEntry[]>([]);
  logs = $state<LogLine[]>([]);
  logSeq = $state<number>(0);

  selectedModelKey = $state<string | null>(null);
  outputDir = $state<string>("");
  formats = $state<OutputFormat[]>(["txt", "srt"]);
  theme = $state<ThemeChoice>("system");

  offline = $state<boolean>(false);
  expired = $state<boolean>(false);
  initialized = $state<boolean>(false);
  busyAction = $state<boolean>(false);
  modelWarning = $state<string | null>(null);
  modelError = $state<string | null>(null);
  submittingQueue = $state<boolean>(false);

  private pollTimer: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private autoLoadedOnce = false;
  private stagedCounter = 0;

  constructor(
    notify: (kind: "error" | "warn" | "info" | "success", title: string, description?: string) => void,
    token?: string,
  ) {
    this.notify = notify;
    this.api = new ApiClient(token ?? initToken(), {
      onExpired: () => {
        this.expired = true;
        this.stopPolling();
      },
      onOfflineChange: (flag) => {
        this.offline = flag;
      },
    });
    this.theme = loadStoredTheme();
    applyThemeAttr(this.theme);
  }

  localGroupItems = $derived.by<ModelSelectItem[]>(() =>
    this.models.map((m) => ({
      value: `local:${m.path}`,
      label: `${m.name || m.file || baseName(m.path)} · ${m.size || "local"}`,
    })),
  );

  downloadGroupItems = $derived.by<ModelSelectItem[]>(() =>
    this.catalog
      .filter((c) => !c.local_path)
      .map((c) => ({
        value: `catalog:${c.id}`,
        label: `${c.name} · ${c.size} (not on disk)`,
      })),
  );

  modelSelectData = $derived.by<ListData>(() => {
    const groups: ListData = [];
    if (this.localGroupItems.length > 0) {
      groups.push({ type: "group", label: "On this machine", items: this.localGroupItems });
    }
    if (this.downloadGroupItems.length > 0) {
      if (groups.length > 0) groups.push({ type: "separator" });
      groups.push({ type: "group", label: "Available to download", items: this.downloadGroupItems });
    }
    return groups;
  });

  selectedLocalModel = $derived.by<ModelEntry | null>(() => {
    const key = this.selectedModelKey;
    if (!key || !key.startsWith("local:")) return null;
    const path = key.slice("local:".length);
    return this.models.find((m) => m.path === path) ?? null;
  });

  selectedCatalogModel = $derived.by<CatalogEntry | null>(() => {
    const key = this.selectedModelKey;
    if (!key) return null;
    if (key.startsWith("catalog:")) {
      const id = key.slice("catalog:".length);
      return this.catalog.find((c) => c.id === id) ?? null;
    }
    const local = this.selectedLocalModel;
    if (local?.catalog_id) {
      return this.catalog.find((c) => c.id === local.catalog_id) ?? null;
    }
    return null;
  });

  activeDownloadForSelected = $derived.by<DownloadRecord | null>(() => {
    const cat = this.selectedCatalogModel;
    if (!cat) return null;
    const matches = this.downloads.filter((d) => d.model_id === cat.id);
    if (!matches.length) return null;
    const active = matches.find((d) => d.state === "downloading" || d.state === "verifying");
    return active ?? matches[matches.length - 1];
  });

  engineStatus = $derived<EngineStatus>(
    this.status?.engine ?? { model_path: null, state: "idle", message: null, backend: null, load_s: null },
  );

  modelState = $derived.by<ModelViewState>(() => {
    const dl = this.activeDownloadForSelected;
    if (dl && (dl.state === "downloading" || dl.state === "verifying")) {
      return dl.state;
    }
    const local = this.selectedLocalModel;
    if (!local) return "not-on-disk";
    const eng = this.engineStatus;
    const matchesEngine = eng.model_path !== null && (eng.model_path === local.path || baseName(eng.model_path) === baseName(local.path));
    if (matchesEngine && eng.state === "loaded") return "loaded";
    if (matchesEngine && eng.state === "loading") return "loading";
    if (matchesEngine && eng.state === "error") return "load-error";
    return "on-disk";
  });

  ffmpegOk = $derived<boolean>(Boolean(this.status?.ffmpeg?.ok));
  nativeOk = $derived<boolean>(this.status?.native ? this.status.native.ok : true);
  nativeDialogs = $derived<boolean>(Boolean(this.status?.native_dialogs));
  mediaExts = $derived<Set<string>>(new Set((this.status?.media_exts ?? []).map((e) => e.toLowerCase())));
  endpointLabel = $derived<string>(
    this.status?.host && this.status?.port ? `${this.status.host}:${this.status.port}` : window.location.host,
  );

  readyStaged = $derived<StagedEntry[]>(this.staged.filter((s) => s.phase === "ready" && Boolean(s.item)));
  hasFinishedJobs = $derived<boolean>(this.jobs.some((j) => TERMINAL_JOB_STATES.has(j.state)));
  hasActiveWork = $derived<boolean>(
    this.jobs.some((j) => !TERMINAL_JOB_STATES.has(j.state)) ||
      this.downloads.some((d) => !TERMINAL_DL_STATES.has(d.state)) ||
      this.engineStatus.state === "loading",
  );

  startDisabledReason = $derived.by<string | null>(() => {
    if (this.expired) return EXPIRED_MSG;
    if (this.offline) return "Server is unreachable.";
    if (!this.ffmpegOk) return "Install ffmpeg before transcribing.";
    if (!this.nativeOk) return "The transcribe.cpp engine library is missing.";
    if (!this.selectedLocalModel) return "Select or download a model first.";
    if (this.readyStaged.length === 0) return "Add at least one audio or video file to start.";
    return null;
  });

  canStartQueue = $derived<boolean>(this.startDisabledReason === null && !this.submittingQueue);

  setTheme(next: ThemeChoice): void {
    this.theme = next;
    applyThemeAttr(next);
    try {
      localStorage.setItem(THEME_KEY, next);
    } catch {
      // Storage unavailable.
    }
  }

  async init(): Promise<void> {
    if (this.disposed) return;
    try {
      const [status, modelsRes, catalogRes, dlRes, jobsRes, logRes] = await Promise.all([
        this.api.getStatus(),
        this.api.getModels(false),
        this.api.getCatalog(),
        this.api.getDownloads(),
        this.api.getJobs(),
        this.api.getLog(0),
      ]);
      if (this.disposed) return;
      this.status = status;
      this.models = modelsRes.models;
      this.catalog = catalogRes.models;
      this.catalogModelsDir = catalogRes.models_dir ?? status.models_dir ?? "";
      this.downloads = dlRes.downloads;
      this.jobs = jobsRes.jobs;
      this.logs = logRes.lines;
      this.logSeq = logRes.next;

      if (status.settings?.output_dir) {
        this.outputDir = status.settings.output_dir;
      } else if (status.default_output_dir) {
        this.outputDir = status.default_output_dir;
      }
      if (status.settings?.formats && status.settings.formats.length > 0) {
        this.formats = status.settings.formats;
      }

      if (!this.selectedModelKey) {
        const defaultPath = modelsRes.default ?? status.settings?.model_path ?? null;
        if (defaultPath && this.models.some((m) => m.path === defaultPath)) {
          this.selectedModelKey = `local:${defaultPath}`;
        } else if (this.models.length > 0) {
          this.selectedModelKey = `local:${this.models[0].path}`;
        } else if (this.catalog.length > 0) {
          const rec = this.catalog.find((c) => c.recommended) ?? this.catalog[0];
          this.selectedModelKey = rec.local_path ? `local:${rec.local_path}` : `catalog:${rec.id}`;
        }
      }

      this.initialized = true;

      if (
        !this.autoLoadedOnce &&
        this.selectedLocalModel &&
        this.nativeOk &&
        this.engineStatus.state === "idle"
      ) {
        this.autoLoadedOnce = true;
        void this.loadModelPath(this.selectedLocalModel.path, { quiet: true });
      }
    } catch (err) {
      this.initialized = true;
      if (!(err instanceof ApiError && err.status === 403)) {
        this.notify("error", "Failed to connect", err instanceof Error ? err.message : String(err));
      }
    } finally {
      this.schedulePoll();
    }
  }

  destroy(): void {
    this.disposed = true;
    this.stopPolling();
  }

  private stopPolling(): void {
    if (this.pollTimer !== null) {
      clearTimeout(this.pollTimer);
      this.pollTimer = null;
    }
  }

  private schedulePoll(): void {
    this.stopPolling();
    if (this.disposed || this.expired) return;
    const delay = this.hasActiveWork ? 600 : 2500;
    this.pollTimer = setTimeout(() => {
      void this.poll();
    }, delay);
  }

  private async poll(): Promise<void> {
    if (this.disposed || this.expired) return;
    const prevDownloadsDone = new Set(
      this.downloads.filter((d) => d.state === "done").map((d) => d.id),
    );
    try {
      const [status, jobsRes, dlRes, logRes] = await Promise.all([
        this.api.getStatus(),
        this.api.getJobs(),
        this.api.getDownloads(),
        this.api.getLog(this.logSeq),
      ]);
      if (this.disposed) return;
      this.status = status;
      this.jobs = jobsRes.jobs;
      this.downloads = dlRes.downloads;
      if (logRes.lines.length > 0) {
        const seen = new Set(this.logs.map((l) => l.seq));
        const fresh = logRes.lines.filter((l) => !seen.has(l.seq));
        if (fresh.length > 0) {
          this.logs = [...this.logs, ...fresh].slice(-500);
        }
        this.logSeq = Math.max(this.logSeq, logRes.next);
      }

      const newlyFinished = dlRes.downloads.find(
        (d) => d.state === "done" && !prevDownloadsDone.has(d.id) && Boolean(d.path),
      );
      if (newlyFinished && newlyFinished.path) {
        await this.refreshModelsAndCatalog();
        const savedPath = newlyFinished.path;
        if (this.selectedModelKey === `catalog:${newlyFinished.model_id}`) {
          this.selectedModelKey = `local:${savedPath}`;
        }
      }
    } catch {
      // Offline banner handles connection errors.
    } finally {
      this.schedulePoll();
    }
  }

  async refreshModelsAndCatalog(): Promise<void> {
    try {
      const [modelsRes, catalogRes] = await Promise.all([
        this.api.getModels(true),
        this.api.getCatalog(),
      ]);
      if (this.disposed) return;
      this.models = modelsRes.models;
      this.catalog = catalogRes.models;
      this.catalogModelsDir = catalogRes.models_dir ?? this.catalogModelsDir;
    } catch (err) {
      this.notify("error", "Could not refresh models", err instanceof Error ? err.message : String(err));
    }
  }

  async selectModelKey(key: string | null): Promise<void> {
    if (!key || key === this.selectedModelKey) return;
    this.selectedModelKey = key;
    this.modelError = null;
    this.modelWarning = null;
    if (key.startsWith("local:")) {
      const path = key.slice("local:".length);
      try {
        const res = await this.api.selectModel(path, true);
        this.modelWarning = res.warning ?? null;
        if (this.nativeOk) {
          void this.loadModelPath(path, { quiet: true });
        }
      } catch (err) {
        this.modelError = err instanceof Error ? err.message : String(err);
      }
    }
  }

  async loadModelPath(path: string, opts?: { quiet?: boolean }): Promise<void> {
    this.modelError = null;
    try {
      const res = await this.api.loadModel(path);
      if (res.engine && this.status) {
        this.status = { ...this.status, engine: res.engine };
      }
      if (res.model) {
        await this.refreshModelsAndCatalog();
        this.selectedModelKey = `local:${res.model.path}`;
      }
      this.schedulePoll();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.modelError = msg;
      if (!opts?.quiet) {
        this.notify("error", "Could not load model", msg);
      }
    }
  }

  async loadSelectedModel(): Promise<void> {
    if (!this.selectedLocalModel) return;
    await this.loadModelPath(this.selectedLocalModel.path);
  }

  async downloadSelectedModel(): Promise<void> {
    const entry = this.selectedCatalogModel;
    if (!entry) return;
    this.modelError = null;
    try {
      const res = await this.api.startDownload(entry.id, true);
      const existing = this.downloads.findIndex((d) => d.id === res.download.id);
      if (existing >= 0) {
        const next = [...this.downloads];
        next[existing] = res.download;
        this.downloads = next;
      } else {
        this.downloads = [...this.downloads, res.download];
      }
      this.schedulePoll();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.modelError = msg;
      this.notify("error", "Could not start download", msg);
    }
  }

  async cancelDownload(downloadId: string): Promise<void> {
    try {
      const res = await this.api.cancelDownload(downloadId);
      if (res.download) {
        this.downloads = this.downloads.map((d) => (d.id === downloadId ? res.download! : d));
      }
      await this.refreshModelsAndCatalog();
    } catch (err) {
      this.notify("error", "Could not cancel download", err instanceof Error ? err.message : String(err));
    }
  }

  async discardPartial(modelId: string): Promise<void> {
    try {
      await this.api.discardDownload(modelId);
      await this.refreshModelsAndCatalog();
      this.notify("info", "Partial download discarded");
    } catch (err) {
      this.notify("error", "Could not discard partial file", err instanceof Error ? err.message : String(err));
    }
  }

  async browseModelNative(): Promise<boolean> {
    if (!this.nativeDialogs) return false;
    try {
      const res = await this.api.openModelDialog();
      if (res.path) {
        await this.setCustomModelPath(res.path);
      }
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 501) return false;
      this.notify("error", "Model picker failed", err instanceof Error ? err.message : String(err));
      return true;
    }
  }

  async setCustomModelPath(rawPath: string): Promise<boolean> {
    const trimmed = rawPath.trim();
    if (!trimmed) return false;
    this.modelError = null;
    try {
      const res = await this.api.selectModel(trimmed, true);
      this.modelWarning = res.warning ?? null;
      await this.refreshModelsAndCatalog();
      this.selectedModelKey = `local:${res.model.path}`;
      if (this.nativeOk) {
        await this.loadModelPath(res.model.path);
      }
      return true;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      this.modelError = msg;
      this.notify("error", "Could not use model file", msg);
      return false;
    }
  }

  async browseFilesNative(): Promise<boolean> {
    if (!this.nativeDialogs) return false;
    try {
      const res = await this.api.openFilesDialog();
      const paths = res.paths ?? [];
      if (paths.length > 0) {
        this.stageLocalPaths(paths);
      }
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 501) return false;
      this.notify("error", "File picker failed", err instanceof Error ? err.message : String(err));
      return true;
    }
  }

  stageLocalPaths(paths: string[]): void {
    const next: StagedEntry[] = [];
    for (const p of paths) {
      const name = baseName(p);
      this.stagedCounter += 1;
      next.push({
        key: `s${this.stagedCounter}`,
        name,
        phase: "ready",
        progress: 1,
        item: { path: p },
      });
    }
    this.staged = [...this.staged, ...next];
  }

  stageDroppedFiles(files: File[]): void {
    for (const file of files) {
      const ext = extOf(file.name);
      if (this.mediaExts.size > 0 && !this.mediaExts.has(ext)) {
        this.notify("warn", `Skipped ${file.name}`, "Not a supported audio or video format.");
        continue;
      }
      this.stagedCounter += 1;
      const key = `s${this.stagedCounter}`;
      const entry: StagedEntry = {
        key,
        name: file.name,
        phase: "uploading",
        progress: 0,
      };
      this.staged = [...this.staged, entry];

      this.api
        .uploadFile(
          file,
          (ratio) => {
            this.staged = this.staged.map((s) => (s.key === key ? { ...s, progress: ratio } : s));
          },
          (abort) => {
            this.staged = this.staged.map((s) => (s.key === key ? { ...s, abort } : s));
          },
        )
        .then((res) => {
          this.staged = this.staged.map((s) =>
            s.key === key
              ? { ...s, phase: "ready", progress: 1, item: { upload_id: res.upload_id }, abort: undefined }
              : s,
          );
        })
        .catch((err) => {
          if (err instanceof ApiError && err.status === -1) {
            this.staged = this.staged.filter((s) => s.key !== key);
            return;
          }
          this.staged = this.staged.map((s) =>
            s.key === key
              ? {
                  ...s,
                  phase: "failed",
                  error: err instanceof Error ? err.message : String(err),
                  abort: undefined,
                }
              : s,
          );
        });
    }
  }

  removeStaged(key: string): void {
    const found = this.staged.find((s) => s.key === key);
    if (found?.abort) found.abort();
    this.staged = this.staged.filter((s) => s.key !== key);
  }

  async startQueue(): Promise<void> {
    if (!this.canStartQueue || !this.selectedLocalModel) return;
    const toSubmit = this.readyStaged;
    const keys = new Set(toSubmit.map((s) => s.key));
    this.submittingQueue = true;
    this.staged = this.staged.map((s) => (keys.has(s.key) ? { ...s, phase: "submitting" } : s));

    try {
      await this.api.submitJobs({
        items: toSubmit.map((s) => s.item!),
        model_path: this.selectedLocalModel.path,
        output_dir: this.outputDir,
        formats: this.formats,
      });
      this.staged = this.staged.filter((s) => !keys.has(s.key));
      await this.poll();
    } catch (err) {
      this.staged = this.staged.map((s) => (keys.has(s.key) ? { ...s, phase: "ready" } : s));
      this.notify("error", "Could not start queue", err instanceof Error ? err.message : String(err));
    } finally {
      this.submittingQueue = false;
    }
  }

  async cancelJob(jobId: string): Promise<void> {
    try {
      await this.api.cancelJob(jobId);
      await this.poll();
    } catch (err) {
      this.notify("error", "Could not cancel job", err instanceof Error ? err.message : String(err));
    }
  }

  async clearFinishedJobs(): Promise<void> {
    try {
      await this.api.clearFinishedJobs();
      this.jobs = this.jobs.filter((j) => !TERMINAL_JOB_STATES.has(j.state));
    } catch (err) {
      this.notify("error", "Could not clear finished jobs", err instanceof Error ? err.message : String(err));
    }
  }

  async changeOutputDirNative(): Promise<boolean> {
    if (!this.nativeDialogs) return false;
    try {
      const res = await this.api.openFolderDialog(this.outputDir);
      if (res.path) {
        await this.setOutputDir(res.path);
      }
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 501) return false;
      this.notify("error", "Folder picker failed", err instanceof Error ? err.message : String(err));
      return true;
    }
  }

  async setOutputDir(rawPath: string): Promise<boolean> {
    const trimmed = rawPath.trim();
    if (!trimmed) return false;
    try {
      const res = await this.api.saveSettings({ output_dir: trimmed });
      if (res.settings?.output_dir) {
        this.outputDir = res.settings.output_dir;
      } else {
        this.outputDir = trimmed;
      }
      return true;
    } catch (err) {
      this.notify("error", "Could not update output folder", err instanceof Error ? err.message : String(err));
      return false;
    }
  }

  async setFormats(next: OutputFormat[]): Promise<void> {
    if (next.length === 0) return;
    const prev = this.formats;
    this.formats = next;
    try {
      const res = await this.api.saveSettings({ formats: next });
      if (res.settings?.formats && res.settings.formats.length > 0) {
        this.formats = res.settings.formats;
      }
    } catch (err) {
      this.formats = prev;
      this.notify("error", "Could not update output formats", err instanceof Error ? err.message : String(err));
    }
  }

  async openOutputFolder(): Promise<void> {
    if (!this.outputDir) return;
    await this.openPath(this.outputDir);
  }

  async openPath(path: string): Promise<void> {
    try {
      await this.api.openPath(path);
    } catch (err) {
      this.notify("error", "Could not open folder", err instanceof Error ? err.message : String(err));
    }
  }
}

export function setAppStore(store: AppStore): void {
  setContext(STORE_KEY, store);
}

export function getAppStore(): AppStore {
  return getContext<AppStore>(STORE_KEY);
}
