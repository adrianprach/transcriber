export type OutputFormat = "txt" | "srt" | "json";

export interface FfmpegStatus {
  ok: boolean;
  path?: string | null;
  message?: string | null;
  install?: string | null;
}

export interface EngineStatus {
  model_path: string | null;
  state: "idle" | "loading" | "loaded" | "error";
  message?: string | null;
  backend?: string | null;
  load_s?: number | null;
}

export interface NativeStatus {
  ok: boolean;
  path?: string | null;
  message?: string | null;
}

export interface UISettings {
  model_path: string | null;
  output_dir: string;
  formats: OutputFormat[];
}

export interface StatusResponse {
  version?: string;
  platform?: string;
  ffmpeg?: FfmpegStatus;
  native_dialogs?: boolean;
  media_exts?: string[];
  settings?: Partial<UISettings>;
  default_output_dir?: string;
  engine?: EngineStatus;
  native?: NativeStatus;
  models_dir?: string;
  host?: string;
  port?: number;
}

export interface ModelEntry {
  path: string;
  file?: string;
  name?: string | null;
  architecture?: string | null;
  size?: string | null;
  size_bytes?: number;
  is_asr?: boolean;
  is_default?: boolean;
  exists?: boolean;
  catalog_id?: string | null;
}

export interface ModelsResponse {
  models: ModelEntry[];
  default?: string | null;
}

export interface CatalogEntry {
  id: string;
  name: string;
  architecture?: string | null;
  languages?: string | null;
  description?: string | null;
  filename: string;
  size_bytes: number;
  size: string;
  recommended?: boolean;
  local_path: string | null;
  partial_bytes?: number;
}

export interface CatalogResponse {
  models_dir?: string;
  models: CatalogEntry[];
}

export interface ModelCheckResponse {
  path: string;
  exists: boolean;
  is_gguf: boolean;
  is_asr: boolean;
  size: string | null;
  loaded: boolean;
}

export type DownloadState =
  | "downloading"
  | "verifying"
  | "done"
  | "error"
  | "cancelled";

export interface DownloadRecord {
  id: string;
  model_id: string;
  name: string;
  state: DownloadState;
  bytes_done: number;
  bytes_total: number;
  progress: number;
  speed_bps?: number | null;
  eta_s?: number | null;
  resumed_from?: number;
  path?: string | null;
  message?: string | null;
}

export interface DownloadsResponse {
  downloads: DownloadRecord[];
}

export type JobState =
  | "queued"
  | "loading_model"
  | "decoding"
  | "transcribing"
  | "writing"
  | "done"
  | "error"
  | "cancelled";

export interface JobRecord {
  id: string;
  name: string;
  state: JobState;
  progress?: number | null;
  elapsed_s?: number | null;
  outputs?: string[];
  message?: string | null;
}

export interface JobsResponse {
  jobs: JobRecord[];
  busy?: boolean;
}

export type LogLevel = "info" | "ok" | "warn" | "error";

export interface LogLine {
  seq: number;
  t: number;
  level: LogLevel;
  text: string;
}

export interface LogResponse {
  lines: LogLine[];
  next: number;
}

export type StagedPhase = "uploading" | "ready" | "submitting" | "failed";

export interface StagedEntry {
  key: string;
  name: string;
  phase: StagedPhase;
  progress: number;
  item?: { upload_id: string } | { path: string };
  error?: string | null;
  abort?: () => void;
}

export interface ToastItem {
  id: number;
  message: string;
  kind: "error" | "warn" | "info";
}
