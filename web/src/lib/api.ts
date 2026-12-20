import type {
  CatalogResponse,
  DownloadRecord,
  DownloadsResponse,
  EngineStatus,
  JobRecord,
  JobsResponse,
  LogResponse,
  ModelCheckResponse,
  ModelEntry,
  ModelsResponse,
  OutputFormat,
  StatusResponse,
  UISettings,
} from "./types";

const TOKEN_KEY = "parakeet-token";
export const EXPIRED_MSG =
  "This page has expired. Close it and run `parakeet-batch ui` again.";
export const OFFLINE_MSG =
  "Can’t reach parakeet-batch. It may have been stopped — run `parakeet-batch ui` again.";

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export interface ApiHooks {
  onExpired: () => void;
  onOfflineChange: (offline: boolean) => void;
}

function errorText(data: unknown, status: number): string {
  if (
    data &&
    typeof data === "object" &&
    "error" in data &&
    typeof (data as { error?: unknown }).error === "string" &&
    (data as { error: string }).error
  ) {
    return (data as { error: string }).error;
  }
  return `Something went wrong (HTTP ${status}).`;
}

export function initToken(): string {
  const url = new URL(window.location.href);
  const fromUrl = url.searchParams.get("t");
  let saved: string | null = null;
  try {
    if (fromUrl) sessionStorage.setItem(TOKEN_KEY, fromUrl);
    saved = sessionStorage.getItem(TOKEN_KEY);
  } catch {
    // Storage disabled: keep token in memory only.
  }
  if (fromUrl) {
    url.searchParams.delete("t");
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
  }
  return fromUrl || saved || "";
}

export class ApiClient {
  readonly token: string;
  private expired = false;
  private offline = false;
  private hooks: ApiHooks;

  constructor(token: string, hooks: ApiHooks) {
    this.token = token;
    this.hooks = hooks;
  }

  markExpired(): void {
    if (this.expired) return;
    this.expired = true;
    this.hooks.onExpired();
  }

  private setOffline(flag: boolean): void {
    if (this.offline === flag || this.expired) return;
    this.offline = flag;
    this.hooks.onOfflineChange(flag);
  }

  private async rawRequest<T>(
    method: "GET" | "POST",
    path: string,
    body?: unknown,
  ): Promise<T> {
    const headers: Record<string, string> = {
      "X-Parakeet-Token": this.token,
    };
    const opts: RequestInit = { method, cache: "no-store", headers };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    let res: Response;
    try {
      res = await fetch(path, opts);
    } catch {
      this.setOffline(true);
      throw new ApiError(OFFLINE_MSG, 0);
    }
    this.setOffline(false);
    let data: unknown = null;
    try {
      data = await res.json();
    } catch {
      // Empty or non-JSON body.
    }
    if (!res.ok) {
      throw new ApiError(errorText(data, res.status), res.status);
    }
    return (data ?? {}) as T;
  }

  // 403 can mean bad token or forbidden path (/api/open); probe /api/status to distinguish.
  async tokenRejected(path: string): Promise<boolean> {
    if (path === "/api/status") return true;
    try {
      await this.rawRequest<StatusResponse>("GET", "/api/status");
      return false;
    } catch (err) {
      return err instanceof ApiError && err.status === 403;
    }
  }

  async request<T>(
    method: "GET" | "POST",
    path: string,
    body?: unknown,
  ): Promise<T> {
    if (this.expired) throw new ApiError(EXPIRED_MSG, 403);
    try {
      return await this.rawRequest<T>(method, path, body);
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 403 &&
        (await this.tokenRejected(path))
      ) {
        this.markExpired();
        throw new ApiError(EXPIRED_MSG, 403);
      }
      throw err;
    }
  }

  getStatus(): Promise<StatusResponse> {
    return this.request<StatusResponse>("GET", "/api/status");
  }

  getModels(refresh = false): Promise<ModelsResponse> {
    return this.request<ModelsResponse>(
      "GET",
      `/api/models${refresh ? "?refresh=1" : ""}`,
    );
  }

  getCatalog(): Promise<CatalogResponse> {
    return this.request<CatalogResponse>("GET", "/api/catalog");
  }

  checkModel(path: string): Promise<ModelCheckResponse> {
    return this.request<ModelCheckResponse>(
      "GET",
      `/api/models/check?path=${encodeURIComponent(path)}`,
    );
  }

  loadModel(path: string): Promise<{ engine?: EngineStatus; model?: ModelEntry }> {
    return this.request("POST", "/api/models/load", { path });
  }

  selectModel(
    path: string,
    saveDefault = true,
  ): Promise<{ model: ModelEntry; warning?: string | null }> {
    return this.request("POST", "/api/models/select", {
      path,
      save_default: saveDefault,
    });
  }

  saveSettings(patch: {
    output_dir?: string;
    formats?: OutputFormat[];
  }): Promise<{ settings?: Partial<UISettings> }> {
    return this.request("POST", "/api/settings", patch);
  }

  startDownload(
    id: string,
    load = true,
  ): Promise<{ download: DownloadRecord }> {
    return this.request("POST", "/api/downloads", { id, load });
  }

  getDownloads(): Promise<DownloadsResponse> {
    return this.request<DownloadsResponse>("GET", "/api/downloads");
  }

  cancelDownload(id: string): Promise<{ download?: DownloadRecord; ok?: boolean }> {
    return this.request(
      "POST",
      `/api/downloads/${encodeURIComponent(id)}/cancel`,
    );
  }

  discardDownload(modelId: string): Promise<{ ok: boolean }> {
    return this.request("POST", "/api/downloads/discard", {
      model_id: modelId,
    });
  }

  getJobs(): Promise<JobsResponse> {
    return this.request<JobsResponse>("GET", "/api/jobs");
  }

  submitJobs(payload: {
    items: Array<{ upload_id: string } | { path: string }>;
    model_path: string;
    output_dir: string;
    formats: OutputFormat[];
  }): Promise<{ job_ids: string[] }> {
    return this.request("POST", "/api/jobs", payload);
  }

  cancelJob(id: string): Promise<{ job?: JobRecord }> {
    return this.request("POST", `/api/jobs/${encodeURIComponent(id)}/cancel`);
  }

  clearFinishedJobs(): Promise<{ ok: boolean }> {
    return this.request("POST", "/api/jobs/clear");
  }

  getLog(after: number): Promise<LogResponse> {
    return this.request<LogResponse>("GET", `/api/log?after=${after}`);
  }

  openPath(path: string): Promise<{ ok: boolean }> {
    return this.request("POST", "/api/open", { path });
  }

  openFilesDialog(): Promise<{ paths?: string[] }> {
    return this.request("POST", "/api/dialog/files");
  }

  openFolderDialog(initial?: string): Promise<{ path?: string | null }> {
    return this.request("POST", "/api/dialog/folder", { initial });
  }

  openModelDialog(): Promise<{ path?: string | null }> {
    return this.request("POST", "/api/dialog/model");
  }

  uploadFile(
    file: File,
    onProgress: (ratio: number) => void,
    onAbortReady: (abort: () => void) => void,
  ): Promise<{ upload_id: string; name: string; size_bytes: number }> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      onAbortReady(() => xhr.abort());
      xhr.open("POST", `/api/upload?name=${encodeURIComponent(file.name)}`);
      xhr.setRequestHeader("X-Parakeet-Token", this.token);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (e) => {
        if (e.lengthComputable && e.total) onProgress(e.loaded / e.total);
      };
      xhr.onload = () => {
        let data: unknown = null;
        try {
          data = JSON.parse(xhr.responseText);
        } catch {
          // Non-JSON response.
        }
        if (xhr.status >= 200 && xhr.status < 300 && data) {
          resolve(
            data as { upload_id: string; name: string; size_bytes: number },
          );
        } else {
          reject(new ApiError(errorText(data, xhr.status), xhr.status));
        }
      };
      xhr.onerror = () => {
        this.setOffline(true);
        reject(new ApiError(OFFLINE_MSG, 0));
      };
      xhr.onabort = () => reject(new ApiError("Cancelled", -1));
      xhr.send(file);
    });
  }
}
